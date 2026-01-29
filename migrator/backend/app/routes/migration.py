"""Migration API routes."""
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from typing import List, Optional
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from ..auth import get_current_user
from ..database import get_db, User, MigrationJob, JobLog, JobStatus
from ..services import MigrationService
from ..clients import VCenterClient

router = APIRouter(prefix="/api/migrations", tags=["migrations"])

# Singleton migration service
_migration_service: Optional[MigrationService] = None


def get_migration_service() -> MigrationService:
    global _migration_service
    if _migration_service is None:
        _migration_service = MigrationService()
    return _migration_service


class NetworkOverride(BaseModel):
    adapter_type: str  # Proxmox adapter type (e.g., vmxnet3, virtio, e1000)
    clone_mac: bool = True  # Whether to clone the MAC address from source


class MigrationRequest(BaseModel):
    vmware_vm_moid: str
    target_node: Optional[str] = None  # None = auto-select least busy
    target_network: str
    target_storage: str
    scsihw: Optional[str] = None  # Optional SCSI controller override (None = auto-detect)
    network_overrides: Optional[List[NetworkOverride]] = None  # Optional overrides for each network adapter


class JobResponse(BaseModel):
    id: int
    vm_name: str
    vmware_vm_id: str
    proxmox_vmid: Optional[int]
    proxmox_node: Optional[str]
    status: str
    current_step: Optional[str]
    progress: int
    error_message: Optional[str]
    created_at: str
    updated_at: str
    completed_at: Optional[str]
    pending_approval_data: Optional[dict] = None  # Data for user approval decisions


class LogResponse(BaseModel):
    id: int
    timestamp: str
    level: str
    message: str


@router.post("/", response_model=JobResponse)
async def start_migration(
    request: MigrationRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    migration_service: MigrationService = Depends(get_migration_service)
):
    """Start a new VM migration."""
    # Get VM details from vCenter
    vcenter = VCenterClient()
    try:
        vm_info = vcenter.get_vm_by_moid(request.vmware_vm_moid)
        if not vm_info:
            raise HTTPException(status_code=404, detail="VM not found in vCenter")
    finally:
        vcenter.disconnect()
    
    # Create migration job
    job = await migration_service.create_migration_job(
        db, vm_info["name"], request.vmware_vm_moid, vm_info
    )
    
    # Convert network overrides to dicts for passing to service
    network_overrides_data = None
    if request.network_overrides:
        network_overrides_data = [no.model_dump() for no in request.network_overrides]

    # Start migration in background
    background_tasks.add_task(
        migration_service.run_migration,
        job.id,
        request.target_node,
        request.target_network,
        request.target_storage,
        request.scsihw,  # User override for SCSI controller type
        network_overrides_data,  # User overrides for network adapters
    )
    
    return _job_to_response(job)


@router.get("/", response_model=List[JobResponse])
async def list_migrations(
    status_filter: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """List all migration jobs."""
    query = select(MigrationJob).order_by(MigrationJob.created_at.desc())
    
    if status_filter:
        try:
            status_enum = JobStatus(status_filter)
            query = query.where(MigrationJob.status == status_enum)
        except ValueError:
            pass
    
    result = await db.execute(query)
    jobs = result.scalars().all()
    
    return [_job_to_response(job) for job in jobs]


@router.get("/{job_id}", response_model=JobResponse)
async def get_migration(
    job_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Get migration job details."""
    result = await db.execute(select(MigrationJob).where(MigrationJob.id == job_id))
    job = result.scalar_one_or_none()
    
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    
    return _job_to_response(job)


@router.get("/{job_id}/logs", response_model=List[LogResponse])
async def get_migration_logs(
    job_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Get logs for a migration job."""
    result = await db.execute(
        select(JobLog).where(JobLog.job_id == job_id).order_by(JobLog.timestamp)
    )
    logs = result.scalars().all()
    
    return [
        LogResponse(
            id=log.id,
            timestamp=str(log.timestamp),
            level=log.level,
            message=log.message
        )
        for log in logs
    ]


@router.post("/{job_id}/cancel")
async def cancel_migration(
    job_id: int,
    current_user: User = Depends(get_current_user),
    migration_service: MigrationService = Depends(get_migration_service)
):
    """Cancel a running migration."""
    success = await migration_service.cancel_migration(job_id)
    return {"success": success}


@router.post("/{job_id}/restart", response_model=JobResponse)
async def restart_migration(
    job_id: int,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    migration_service: MigrationService = Depends(get_migration_service)
):
    """Restart a failed migration from where it left off."""
    # Get the job
    result = await db.execute(select(MigrationJob).where(MigrationJob.id == job_id))
    job = result.scalar_one_or_none()

    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    # Allow restart for failed, cancelled, or running with cleanup pending
    cleanup_pending = job.current_step and "Cleanup pending" in job.current_step
    if job.status not in [JobStatus.FAILED, JobStatus.CANCELLED] and not cleanup_pending:
        raise HTTPException(status_code=400, detail=f"Can only restart failed or cancelled jobs, current status: {job.status.value}")

    # Clear the error and reset status
    job.status = JobStatus.PENDING
    job.error_message = None
    await db.commit()

    # Use stored target values or defaults
    target_node = job.proxmox_node
    target_network = job.target_network or "vmbr0"
    target_storage = job.target_storage or "local-lvm"

    # Start migration in background (will resume from last completed step)
    migration_service.start_migration_async(
        job_id=job.id,
        target_node=target_node,
        target_network=target_network,
        target_storage=target_storage,
    )

    # Refresh job from db
    await db.refresh(job)
    return _job_to_response(job)


class CleanupRequest(BaseModel):
    delete_volumes: bool = False
    restart_source_vm: bool = False


@router.post("/{job_id}/cleanup")
async def cleanup_migration(
    job_id: int,
    request: CleanupRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    migration_service: MigrationService = Depends(get_migration_service)
):
    """Clean up a failed migration.

    Removes Proxmox VM if created, detaches LUNs from host group,
    removes multipath devices from all nodes.

    Options:
    - delete_volumes: Also delete cloned volumes from Pure Storage
    - restart_source_vm: Power on the source VMware VM
    """
    # Get the job
    result = await db.execute(select(MigrationJob).where(MigrationJob.id == job_id))
    job = result.scalar_one_or_none()

    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    if job.status not in [JobStatus.FAILED, JobStatus.CANCELLED]:
        raise HTTPException(
            status_code=400,
            detail=f"Can only cleanup failed or cancelled jobs, current status: {job.status.value}"
        )

    success = await migration_service.cleanup_failed_migration(
        job_id,
        delete_volumes=request.delete_volumes,
        restart_source_vm=request.restart_source_vm,
    )

    return {"success": success, "message": "Cleanup completed" if success else "Cleanup failed"}


@router.post("/{job_id}/approve", response_model=JobResponse)
async def approve_migration(
    job_id: int,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    migration_service: MigrationService = Depends(get_migration_service)
):
    """Approve a paused migration and continue execution.

    Used when the migration requires user approval (e.g., disk size-matching).
    """
    result = await db.execute(select(MigrationJob).where(MigrationJob.id == job_id))
    job = result.scalar_one_or_none()

    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    if job.status != JobStatus.PENDING_APPROVAL:
        raise HTTPException(
            status_code=400,
            detail=f"Can only approve jobs pending approval, current status: {job.status.value}"
        )

    # Resume migration in background (approval data is preserved for the resume)
    migration_service.start_migration_async(
        job_id=job.id,
        target_node=job.proxmox_node,
        target_network=job.target_network or "vmbr0",
        target_storage=job.target_storage or "local-lvm",
    )

    # Refresh and return
    await db.refresh(job)
    return _job_to_response(job)


@router.post("/{job_id}/reject")
async def reject_migration(
    job_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    migration_service: MigrationService = Depends(get_migration_service)
):
    """Reject a paused migration and cancel it.

    Used when the user doesn't approve the pending action (e.g., disk size-matching).
    """
    result = await db.execute(select(MigrationJob).where(MigrationJob.id == job_id))
    job = result.scalar_one_or_none()

    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    if job.status != JobStatus.PENDING_APPROVAL:
        raise HTTPException(
            status_code=400,
            detail=f"Can only reject jobs pending approval, current status: {job.status.value}"
        )

    # Mark as cancelled
    job.status = JobStatus.CANCELLED
    job.error_message = "Migration rejected by user"
    job.pending_approval_data = None
    await db.commit()

    return {"success": True, "message": "Migration rejected and cancelled"}


def _job_to_response(job: MigrationJob) -> JobResponse:
    return JobResponse(
        id=job.id,
        vm_name=job.vm_name,
        vmware_vm_id=job.vmware_vm_id,
        proxmox_vmid=job.proxmox_vmid,
        proxmox_node=job.proxmox_node,
        status=job.status.value,
        current_step=job.current_step,
        progress=job.progress,
        error_message=job.error_message,
        created_at=str(job.created_at),
        updated_at=str(job.updated_at),
        completed_at=str(job.completed_at) if job.completed_at else None,
        pending_approval_data=job.pending_approval_data,
    )

