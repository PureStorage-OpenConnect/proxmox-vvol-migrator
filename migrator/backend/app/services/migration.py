"""Migration orchestration service."""
import asyncio
import os
from datetime import datetime
from typing import Optional, List, Dict, Any, Callable
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from ..database import MigrationJob, JobLog, JobStatus, async_session_maker
from ..clients import VCenterClient, PureStorageClient, ProxmoxClient
from ..config import settings


class ApprovalRequired(Exception):
    """Raised when migration workflow needs user approval to continue."""
    def __init__(self, message: str, approval_data: dict):
        super().__init__(message)
        self.approval_data = approval_data


def get_setting(env_key: str, settings_attr: str, default=None):
    """Get setting from env (runtime) or settings (startup), with fallback."""
    return os.environ.get(env_key) or getattr(settings, settings_attr, default)


class MigrationService:
    """Orchestrates the full VM migration workflow."""
    
    def __init__(self):
        self.vcenter = VCenterClient()
        self.pure = PureStorageClient()
        self.proxmox = ProxmoxClient()
        self._running_jobs: Dict[int, asyncio.Task] = {}
    
    async def log(self, db: AsyncSession, job_id: int, message: str, level: str = "info"):
        """Add a log entry for a job."""
        log_entry = JobLog(job_id=job_id, message=message, level=level)
        db.add(log_entry)
        await db.commit()
        print(f"[Job {job_id}] [{level.upper()}] {message}")
    
    async def update_job(
        self,
        db: AsyncSession,
        job_id: int,
        status: Optional[JobStatus] = None,
        current_step: Optional[str] = None,
        progress: Optional[int] = None,
        error_message: Optional[str] = None,
        proxmox_vmid: Optional[int] = None,
        proxmox_node: Optional[str] = None,
        completed_steps: Optional[list] = None,
        cloned_volumes: Optional[list] = None,
        target_storage: Optional[str] = None,
        target_network: Optional[str] = None,
        pending_approval_data: Optional[dict] = None,
    ):
        """Update job status."""
        result = await db.execute(select(MigrationJob).where(MigrationJob.id == job_id))
        job = result.scalar_one_or_none()

        if job:
            if status:
                job.status = status
                if status in [JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED]:
                    job.completed_at = datetime.utcnow()
            if current_step:
                job.current_step = current_step
            if progress is not None:
                job.progress = progress
            if error_message:
                job.error_message = error_message
            if proxmox_vmid:
                job.proxmox_vmid = proxmox_vmid
            if proxmox_node:
                job.proxmox_node = proxmox_node
            if completed_steps is not None:
                # Make a copy to ensure SQLAlchemy detects the change
                job.completed_steps = list(completed_steps) if completed_steps else []
            if cloned_volumes is not None:
                # Make a copy to ensure SQLAlchemy detects the change
                job.cloned_volumes = list(cloned_volumes) if cloned_volumes else []
            if target_storage:
                job.target_storage = target_storage
            if target_network:
                job.target_network = target_network
            if pending_approval_data is not None:
                job.pending_approval_data = pending_approval_data

            job.updated_at = datetime.utcnow()
            await db.commit()
    
    async def create_migration_job(
        self,
        db: AsyncSession,
        vm_name: str,
        vmware_vm_id: str,
        config_snapshot: Dict[str, Any],
    ) -> MigrationJob:
        """Create a new migration job."""
        job = MigrationJob(
            vm_name=vm_name,
            vmware_vm_id=vmware_vm_id,
            config_snapshot=config_snapshot,
            status=JobStatus.PENDING,
        )
        db.add(job)
        await db.commit()
        await db.refresh(job)
        return job
    
    async def run_migration(
        self,
        job_id: int,
        target_node: Optional[str],
        target_network: str,
        target_storage: str,
        scsihw_override: Optional[str] = None,
        network_overrides: Optional[List[Dict[str, Any]]] = None,
    ):
        """Run the full migration workflow."""
        async with async_session_maker() as db:
            try:
                await self._execute_migration(db, job_id, target_node, target_network, target_storage, scsihw_override, network_overrides)
            except ApprovalRequired as e:
                # Workflow paused for user approval - don't treat as failure
                await self.update_job(
                    db, job_id,
                    status=JobStatus.PENDING_APPROVAL,
                    current_step="Awaiting approval for disk mapping",
                    pending_approval_data=e.approval_data,
                )
                await self.log(db, job_id, f"Migration paused: {str(e)}", "warning")
                # Don't re-raise - this is an expected pause, not an error
            except Exception as e:
                await self.log(db, job_id, f"Migration failed: {str(e)}", "error")
                await self.update_job(db, job_id, status=JobStatus.FAILED, error_message=str(e))
                raise

    async def _execute_migration(
        self,
        db: AsyncSession,
        job_id: int,
        target_node: Optional[str],
        target_network: str,
        target_storage: str,
        scsihw_override: Optional[str] = None,
        network_overrides: Optional[List[Dict[str, Any]]] = None,
    ):
        """Execute the migration steps. Supports resuming from failed step."""
        # Get job and config
        result = await db.execute(select(MigrationJob).where(MigrationJob.id == job_id))
        job = result.scalar_one()
        config = job.config_snapshot
        completed_steps = job.completed_steps or []
        cloned_volumes = job.cloned_volumes or []
        pending_approval_data = job.pending_approval_data or {}

        def step_done(step: str) -> bool:
            return step in completed_steps

        async def mark_step_done(step: str):
            nonlocal completed_steps
            if step not in completed_steps:
                # Create a NEW list to ensure SQLAlchemy detects the change
                completed_steps = completed_steps + [step]
                await self.update_job(db, job_id, completed_steps=completed_steps)
                await self.log(db, job_id, f"[DEBUG] Marked step complete: {step}, all steps: {completed_steps}")

        await self.update_job(db, job_id, status=JobStatus.RUNNING, current_step="Starting migration", progress=0,
                              target_storage=target_storage, target_network=target_network)

        is_resume = len(completed_steps) > 0
        if is_resume:
            await self.log(db, job_id, f"Resuming migration of VM: {job.vm_name} (completed steps: {', '.join(completed_steps)})")
        else:
            await self.log(db, job_id, f"Starting migration of VM: {job.vm_name}")

        # Step 1: Determine target node
        if not step_done("select_node"):
            await self.update_job(db, job_id, current_step="Selecting Proxmox node", progress=5)
            if not target_node:
                target_node = job.proxmox_node or self.proxmox.get_least_busy_node()
            await self.log(db, job_id, f"Target Proxmox node: {target_node}")
            await self.update_job(db, job_id, proxmox_node=target_node)
            await mark_step_done("select_node")
        else:
            target_node = job.proxmox_node
            await self.log(db, job_id, f"Skipping node selection (already set: {target_node})")

        # Step 2: Shutdown VMware VM
        if not step_done("shutdown_vmware"):
            await self.update_job(db, job_id, current_step="Shutting down VMware VM", progress=10)
            await self.log(db, job_id, "Initiating VMware VM shutdown")
            await asyncio.to_thread(self.vcenter.shutdown_vm, job.vmware_vm_id)
            await self._wait_for_vmware_shutdown(db, job_id, job.vmware_vm_id)
            await self.log(db, job_id, "VMware VM shutdown complete")
            await mark_step_done("shutdown_vmware")
        else:
            await self.log(db, job_id, "Skipping VMware shutdown (already done)")

        # Step 3: Clone vVols on Pure
        if not step_done("clone_vvols"):
            await self.update_job(db, job_id, current_step="Cloning vVols on Pure Storage", progress=20)

            # Check if we're resuming after user approval of disk mappings
            approved_mappings = None
            if pending_approval_data.get("reason") == "size_matching":
                approved_mappings = pending_approval_data.get("disk_mappings")
                if approved_mappings:
                    await self.log(db, job_id, "Using user-approved disk mappings")

            cloned_volumes = await self._clone_vvols(db, job_id, config, approved_mappings=approved_mappings)
            # Clear pending approval data after successful cloning
            await self.update_job(db, job_id, cloned_volumes=cloned_volumes, pending_approval_data={})
            await mark_step_done("clone_vvols")
        else:
            await self.log(db, job_id, f"Skipping vVol cloning (already done, {len(cloned_volumes)} volumes)")

        # Step 4: Attach cloned LUNs to Proxmox host group
        if not step_done("attach_luns"):
            await self.update_job(db, job_id, current_step="Attaching LUNs to Proxmox", progress=30)
            await self._attach_luns_to_proxmox(db, job_id, cloned_volumes)
            await mark_step_done("attach_luns")
        else:
            await self.log(db, job_id, "Skipping LUN attach (already done)")

        # Step 5: Rescan SCSI on Proxmox node
        if not step_done("rescan_scsi"):
            await self.update_job(db, job_id, current_step="Rescanning storage devices", progress=35)
            await self.log(db, job_id, "Rescanning FC/iSCSI/NVMe devices...")
            await asyncio.to_thread(self.proxmox.rescan_scsi, target_node)
            await asyncio.sleep(10)  # Give extra time for multipath devices to appear

            # Verify devices exist before creating VM (with retries)
            max_retries = 5
            for vol in cloned_volumes:
                wwn = vol.get("wwn", "")
                if wwn:
                    device_path = f"/dev/mapper/{wwn}"
                    device_exists = False

                    for attempt in range(max_retries):
                        device_exists = await asyncio.to_thread(
                            self.proxmox.check_device_exists, target_node, device_path
                        )
                        if device_exists:
                            break

                        if attempt < max_retries - 1:
                            await self.log(db, job_id, f"Device {wwn} not found in multipath (attempt {attempt + 1}/{max_retries}), rescanning...", "warning")
                            await asyncio.to_thread(self.proxmox.rescan_scsi, target_node)
                            await asyncio.sleep(10)  # Wait longer between retries

                    if not device_exists:
                        raise RuntimeError(f"Device {device_path} not found after {max_retries} rescan attempts. Check FC/iSCSI connectivity and that the LUN is mapped to the host group.")

                    await self.log(db, job_id, f"Verified device in multipath: {device_path}")
            await mark_step_done("rescan_scsi")
        else:
            await self.log(db, job_id, "Skipping SCSI rescan (already done)")

        # Step 6: Create Proxmox VM
        vmid = job.proxmox_vmid
        if not step_done("create_vm"):
            await self.update_job(db, job_id, current_step="Creating Proxmox VM", progress=40)
            vmid = await self._create_proxmox_vm(db, job_id, target_node, target_network, target_storage, config, cloned_volumes, scsihw_override, network_overrides)
            await self.update_job(db, job_id, proxmox_vmid=vmid)
            await mark_step_done("create_vm")
        else:
            await self.log(db, job_id, f"Skipping VM creation (already exists: VMID {vmid})")

        # Step 7: Start Proxmox VM
        if not step_done("start_vm"):
            await self.update_job(db, job_id, current_step="Starting Proxmox VM", progress=50)
            await asyncio.to_thread(self.proxmox.start_vm, target_node, vmid)
            await self.log(db, job_id, f"Proxmox VM {vmid} started")
            await mark_step_done("start_vm")
        else:
            await self.log(db, job_id, f"Skipping VM start (already done)")

        # Step 8: Run live mirror to migrate disks to datastore
        if not step_done("live_mirror"):
            await self.update_job(db, job_id, current_step="Migrating disks to datastore", progress=55)
            await self.log(db, job_id, f"Running live disk migration to storage '{target_storage}'")

            # Create a queue to collect log lines from the sync callback
            import queue
            log_queue = queue.Queue()

            def log_callback(line: str):
                """Callback to collect log lines from live_mirror script."""
                log_queue.put(line)

            async def process_logs():
                """Process log lines from the queue and write to job log."""
                while True:
                    try:
                        line = log_queue.get_nowait()
                        await self.log(db, job_id, f"[mirror] {line}")
                    except queue.Empty:
                        break
                    await asyncio.sleep(0)

            # Run live mirror in thread with periodic log processing
            import concurrent.futures
            loop = asyncio.get_event_loop()

            with concurrent.futures.ThreadPoolExecutor() as executor:
                future = executor.submit(
                    self.proxmox.run_live_mirror,
                    target_node, vmid, target_storage, log_callback
                )

                # Poll for completion while processing logs
                while not future.done():
                    await process_logs()
                    await asyncio.sleep(0.5)

                # Process any remaining logs
                await process_logs()

                # Get result (raises exception if failed)
                future.result()

            await self.log(db, job_id, "Disk migration complete")
            await mark_step_done("live_mirror")
        else:
            await self.log(db, job_id, "Skipping live mirror (already done)")

        # Step 8.5: Verify disk switchover - ensure raw devices are no longer in use
        if not step_done("verify_switchover"):
            await self.update_job(db, job_id, current_step="Verifying disk switchover", progress=88)
            await self._verify_disk_switchover(db, job_id, target_node, cloned_volumes)
            await mark_step_done("verify_switchover")
        else:
            await self.log(db, job_id, "Skipping switchover verification (already done)")

        # Step 9: Cleanup - disconnect LUNs from all Proxmox nodes
        cleanup_success = True
        if not step_done("cleanup_luns"):
            await self.update_job(db, job_id, current_step="Cleaning up LUNs", progress=90)
            cleanup_success = await self._cleanup_luns(db, job_id, cloned_volumes)
            if cleanup_success:
                await mark_step_done("cleanup_luns")
            else:
                await self.log(db, job_id, "LUN cleanup failed - migration not marked complete. Click Restart to retry cleanup.", "error")
        else:
            await self.log(db, job_id, "Skipping LUN cleanup (already done)")

        # Done! (only if cleanup succeeded)
        if cleanup_success:
            await self.update_job(db, job_id, status=JobStatus.COMPLETED, current_step="Migration complete", progress=100)
            await self.log(db, job_id, f"Migration complete! VM {job.vm_name} is now running on Proxmox as VMID {vmid}")
        else:
            await self.update_job(db, job_id, current_step="Cleanup pending - click Restart", progress=95)
            await self.log(db, job_id, f"VM {job.vm_name} is running on Proxmox as VMID {vmid}, but LUN cleanup is pending")

    async def _wait_for_vmware_shutdown(self, db: AsyncSession, job_id: int, vm_moid: str, timeout: int = 300):
        """Wait for VMware VM to shutdown."""
        for _ in range(timeout // 5):
            vm_info = await asyncio.to_thread(self.vcenter.get_vm_by_moid, vm_moid)
            if vm_info and vm_info.get("power_state") == "poweredOff":
                return
            await asyncio.sleep(5)
        raise TimeoutError(f"VMware VM did not shutdown within {timeout} seconds")

    async def _analyze_disk_mappings(
        self, db: AsyncSession, job_id: int, config: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """Analyze vVol disk mappings without cloning.

        Returns a list of disk mappings with match_method indicating how each was matched:
        - 'vvol_id': Matched via PURE_VVOL_ID tag (reliable)
        - 'size': Matched by disk size (may be ambiguous)
        - 'not_found': Could not find matching Pure volume
        """
        disk_mappings = []
        vm_name = config["name"]
        vcenter_disks = config.get("disks", [])
        vvol_disks = [d for d in vcenter_disks if d.get("is_vvol")]

        await self.log(db, job_id, f"Analyzing disk mappings for VM: {vm_name} ({len(vvol_disks)} vVol disks)")

        # Build a mapping of vvol_id -> Pure volume
        await self.log(db, job_id, "Building vvol_id to volume mapping...")
        vvol_id_to_vol = await asyncio.to_thread(self.pure.build_vvol_id_to_volume_map, vm_name)
        await self.log(db, job_id, f"Found {len(vvol_id_to_vol)} vVol ID mappings")

        # Also get all volumes by name as fallback
        vm_vvols = await asyncio.to_thread(self.pure.find_vvols_for_vm, vm_name)
        data_vvols = [v for v in vm_vvols if "/Data-" in v.get("name", "") or "-Data-" in v.get("name", "")]
        data_vvols_copy = list(data_vvols)  # Copy for size matching
        await self.log(db, job_id, f"Found {len(data_vvols)} Data volumes for VM by name")

        disk_index = 0
        for vcenter_disk in vcenter_disks:
            if not vcenter_disk.get("is_vvol"):
                continue

            vvol_id = vcenter_disk.get("vvol_id", "")
            disk_label = vcenter_disk.get("label", f"Disk {disk_index}")
            disk_size = vcenter_disk.get("size_gb", 0)

            mapping = {
                "disk_index": disk_index,
                "disk_label": disk_label,
                "disk_size": disk_size,
                "vvol_id": vvol_id,
                "source_volume": None,
                "match_method": "not_found",
            }

            # Try vvol_id mapping first (reliable)
            source_vol = vvol_id_to_vol.get(vvol_id)
            if source_vol:
                mapping["source_volume"] = source_vol["name"]
                mapping["match_method"] = "vvol_id"
            else:
                # Fallback: direct lookup by vvol_id
                source_vol = await asyncio.to_thread(self.pure.find_vvol_by_id, vvol_id)
                if source_vol:
                    mapping["source_volume"] = source_vol["name"]
                    mapping["match_method"] = "vvol_id"

            if not source_vol:
                # Last resort: size matching (potentially ambiguous)
                for dv in data_vvols_copy:
                    if abs(dv.get("size_gb", 0) - disk_size) < 0.1:
                        source_vol = dv
                        data_vvols_copy.remove(dv)
                        mapping["source_volume"] = source_vol["name"]
                        mapping["match_method"] = "size"
                        break

            disk_mappings.append(mapping)
            disk_index += 1

        return disk_mappings

    async def _clone_vvols(
        self,
        db: AsyncSession,
        job_id: int,
        config: Dict[str, Any],
        approved_mappings: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        """Clone vVol disks on Pure Storage.

        Uses vCenter's disk list as the source of truth for disk ordering.
        This ensures disk 0 in VMware becomes scsi0 in Proxmox, etc.

        If approved_mappings is provided (from user approval), uses those mappings directly.
        Otherwise, analyzes mappings and raises ApprovalRequired if size matching is needed.
        """
        vm_name = config["name"]

        # If we don't have approved mappings, analyze and check for size matching
        if approved_mappings is None:
            disk_mappings = await self._analyze_disk_mappings(db, job_id, config)

            # Check if any disk requires size matching
            size_matched = [m for m in disk_mappings if m["match_method"] == "size"]
            not_found = [m for m in disk_mappings if m["match_method"] == "not_found"]

            if not_found:
                not_found_labels = [m["disk_label"] for m in not_found]
                raise RuntimeError(f"Could not find Pure volumes for: {', '.join(not_found_labels)}")

            if size_matched:
                # Pause for user approval
                await self.log(
                    db, job_id,
                    f"WARNING: {len(size_matched)} disk(s) matched by SIZE only (vvol_id tags not found). "
                    "This may result in incorrect disk ordering if multiple disks have similar sizes.",
                    "warning"
                )
                for m in size_matched:
                    await self.log(
                        db, job_id,
                        f"  - {m['disk_label']} ({m['disk_size']:.1f} GB) -> {m['source_volume']} [SIZE MATCH]",
                        "warning"
                    )
                await self.log(db, job_id, "Pausing for user approval...", "warning")

                raise ApprovalRequired(
                    "Disk mapping requires size-based matching. Please review and approve.",
                    {
                        "reason": "size_matching",
                        "message": "Some disks could not be matched by vVol ID and were matched by size instead. "
                                   "This could result in incorrect disk ordering if multiple disks have similar sizes.",
                        "disk_mappings": disk_mappings,
                        "size_matched_count": len(size_matched),
                    }
                )

            # All disks matched by vvol_id - proceed without approval
            approved_mappings = disk_mappings

        # Perform the actual cloning using the approved mappings
        cloned = []
        for mapping in approved_mappings:
            if not mapping.get("source_volume"):
                continue

            disk_index = mapping["disk_index"]
            disk_label = mapping["disk_label"]
            source_vol_name = mapping["source_volume"]
            match_method = mapping.get("match_method", "unknown")

            await self.log(db, job_id, f"Cloning {disk_label}: {source_vol_name} (matched via {match_method})")

            clone_name = f"proxmox-{vm_name}-disk-{disk_index}"
            cloned_vol = await asyncio.to_thread(self.pure.clone_volume, source_vol_name, clone_name)

            if cloned_vol.get("renamed"):
                await self.log(
                    db, job_id,
                    f"  Warning: Volume renamed from '{cloned_vol.get('original_name')}' to '{cloned_vol['name']}' (name conflict)",
                    "warning"
                )

            # Log and verify WWN
            wwn_from_clone = cloned_vol.get("wwn", "unknown")
            serial_from_clone = cloned_vol.get("serial", "unknown")
            await self.log(db, job_id, f"  Clone response: Serial: {serial_from_clone} | WWN: {wwn_from_clone}")

            verified_wwn = await asyncio.to_thread(self.pure.get_volume_wwn, cloned_vol["name"])
            if verified_wwn:
                await self.log(db, job_id, f"  Array query:    Serial: {verified_wwn['serial']} | WWN: {verified_wwn['wwn']}")
                if verified_wwn["wwn"] != wwn_from_clone:
                    await self.log(db, job_id, f"  WARNING: WWN mismatch! Clone: {wwn_from_clone}, Array: {verified_wwn['wwn']}", "warning")
                    cloned_vol["wwn"] = verified_wwn["wwn"]
                    cloned_vol["serial"] = verified_wwn["serial"]
            else:
                await self.log(db, job_id, f"  Warning: Could not verify WWN from array for {cloned_vol['name']}", "warning")

            cloned_vol["disk_index"] = disk_index
            cloned_vol["source_label"] = disk_label
            cloned_vol["match_method"] = match_method
            cloned.append(cloned_vol)

        if not cloned:
            raise RuntimeError(f"No vVol volumes found for VM {vm_name}")

        disk_list = ", ".join([f"disk-{c['disk_index']}" for c in cloned])
        await self.log(db, job_id, f"Cloned {len(cloned)} disk(s) in order: {disk_list}")
        return cloned

    async def _attach_luns_to_proxmox(self, db: AsyncSession, job_id: int, volumes: List[Dict[str, Any]]):
        """Attach cloned volumes to Proxmox host group.

        Before attaching, adds LVM filter on all nodes to prevent VG activation.
        """
        host_group = get_setting("PURE_PROXMOX_HOST_GROUP", "pure_proxmox_host_group")
        if not host_group:
            raise RuntimeError("Pure Storage host group not configured. Set PURE_PROXMOX_HOST_GROUP in settings.")

        for vol in volumes:
            wwn = vol.get("wwn", "")

            # Add LVM filter BEFORE presenting the LUN to prevent VG activation
            if wwn:
                await self.log(db, job_id, f"Adding LVM filter for {wwn} on all nodes")
                await asyncio.to_thread(self.proxmox.add_lvm_filter, wwn)

            await self.log(db, job_id, f"Attaching {vol['name']} to host group {host_group}")
            await asyncio.to_thread(self.pure.attach_volume_to_host_group, vol["name"], host_group)

    async def _create_proxmox_vm(
        self,
        db: AsyncSession,
        job_id: int,
        node: str,
        network: str,
        target_storage: str,
        config: Dict[str, Any],
        volumes: List[Dict[str, Any]],
        scsihw_override: Optional[str] = None,
        network_overrides: Optional[List[Dict[str, Any]]] = None,
    ) -> int:
        """Create the Proxmox VM with raw LUN disks."""
        vmid = await asyncio.to_thread(self.proxmox.get_next_vmid)

        # Build disk config - use raw LUN paths
        disks = []
        for vol in volumes:
            idx = vol["disk_index"]
            wwn = vol.get("wwn", "")
            disk_path = f"/dev/mapper/{wwn}"
            size_gb = int(vol.get("size_gb", 100))
            disks.append({f"scsi{idx}": f"{disk_path},size={size_gb}G"})

        # Network config - apply overrides if provided, otherwise auto-detect
        source_networks = config.get("networks", [])
        networks = []
        for idx, src_net in enumerate(source_networks):
            src_mac = src_net.get("mac_address", "")
            vmware_type = src_net.get("type", "VirtualVmxnet3")

            # Check for user overrides for this adapter
            if network_overrides and idx < len(network_overrides):
                override = network_overrides[idx]
                adapter_type = override.get("adapter_type", "virtio")
                clone_mac = override.get("clone_mac", True)
                await self.log(db, job_id, f"net{idx}: user override - adapter={adapter_type}, clone_mac={clone_mac}")
            else:
                # Auto-detect adapter type from VMware
                if "Vmxnet3" in vmware_type:
                    adapter_type = "vmxnet3"
                elif "E1000" in vmware_type:
                    adapter_type = "e1000"
                else:
                    adapter_type = "virtio"  # Default fallback
                clone_mac = True  # Default to cloning MAC
                await self.log(db, job_id, f"net{idx}: auto-detected {vmware_type} -> {adapter_type}")

            net_config = f"{adapter_type},bridge={network}"
            if clone_mac and src_mac:
                net_config += f",macaddr={src_mac}"
                await self.log(db, job_id, f"net{idx}: cloning MAC {src_mac}")
            elif not clone_mac:
                await self.log(db, job_id, f"net{idx}: generating new MAC (not cloning)")

            networks.append({f"net{idx}": net_config})

        # Fallback if no source networks found
        if not networks:
            networks = [{"net0": f"virtio,bridge={network}"}]

        # Get firmware type from source VM config
        firmware = config.get("firmware", "bios")
        await self.log(db, job_id, f"Source VM firmware: {firmware}")

        # Get SCSI controller type - use user override if provided, otherwise auto-detect from source VM
        vmware_scsi = config.get("scsi_controller")
        if scsihw_override:
            proxmox_scsihw = scsihw_override
            await self.log(db, job_id, f"SCSI controller: user override -> {proxmox_scsihw} (source was: {vmware_scsi or 'unknown'})")
        else:
            proxmox_scsihw = self.proxmox.map_vmware_scsi_to_proxmox(vmware_scsi)
            await self.log(db, job_id, f"SCSI controller: auto-detected {vmware_scsi or 'unknown'} -> {proxmox_scsihw}")

        await self.log(db, job_id, f"Creating Proxmox VM {vmid}: {config['name']} (firmware: {firmware}, scsihw: {proxmox_scsihw})")

        # Use the target_storage passed in for EFI disk

        await asyncio.to_thread(
            self.proxmox.create_vm,
            node,
            vmid,
            config["name"],
            config.get("cpu_count", 2),
            config.get("memory_mb", 4096),
            disks,
            networks,
            firmware=firmware,
            efi_storage=target_storage,
            scsihw=proxmox_scsihw,
        )

        return vmid

    async def _verify_disk_switchover(
        self, db: AsyncSession, job_id: int, target_node: str, volumes: List[Dict[str, Any]]
    ):
        """Verify that the VM is no longer using the raw multipath devices.

        After live_mirror completes, the VM should be using the LVM storage, not
        the raw multipath devices. This step verifies that before we clean up.
        """
        await self.log(db, job_id, "Verifying disk switchover completed successfully...")

        max_retries = 3
        retry_delay = 5  # seconds

        for vol in volumes:
            wwn = vol.get("wwn", "")
            if not wwn:
                continue

            await self.log(db, job_id, f"Checking if device {wwn} is still in use on {target_node}...")

            for attempt in range(max_retries):
                try:
                    in_use, details = await asyncio.to_thread(
                        self.proxmox.is_device_in_use, target_node, wwn
                    )

                    if not in_use:
                        await self.log(db, job_id, f"Device {wwn} is no longer in use - switchover verified")
                        break
                    else:
                        if attempt < max_retries - 1:
                            await self.log(db, job_id, f"Device {wwn} still in use ({details}), waiting {retry_delay}s... (attempt {attempt + 1}/{max_retries})")
                            await asyncio.sleep(retry_delay)
                        else:
                            await self.log(
                                db, job_id,
                                f"WARNING: Device {wwn} is still in use after {max_retries} attempts: {details}. "
                                "The VM may still be using the raw device. A VM reboot may be required after migration.",
                                "warning"
                            )
                except Exception as e:
                    await self.log(db, job_id, f"Warning: could not verify device status: {e}", "warning")
                    break

        await self.log(db, job_id, "Disk switchover verification complete")

    async def _cleanup_luns(self, db: AsyncSession, job_id: int, volumes: List[Dict[str, Any]]) -> bool:
        """Cleanup: disconnect and delete cloned LUNs.

        This follows a safe order:
        1. Verify device is not in use on any node
        2. Clean up host-side (multipath, SCSI) on all nodes
        3. Verify cleanup succeeded on all nodes
        4. Only then detach from array and delete volume

        Returns True if all volumes were cleaned up successfully, False if any failed.
        """
        host_group = get_setting("PURE_PROXMOX_HOST_GROUP", "pure_proxmox_host_group")
        all_cleaned = True

        # Get all Proxmox nodes
        nodes = await asyncio.to_thread(self.proxmox.list_nodes)

        for vol in volumes:
            wwn = vol.get("wwn", "")
            vol_name = vol["name"]

            if not wwn:
                await self.log(db, job_id, f"Skipping cleanup for {vol_name} - no WWN", "warning")
                continue

            # Step 1: Verify device is not in use on any node
            await self.log(db, job_id, f"Verifying device {wwn} is not in use on any node...")
            device_in_use = False
            for node in nodes:
                try:
                    in_use, details = await asyncio.to_thread(
                        self.proxmox.is_device_in_use, node["name"], wwn
                    )
                    if in_use:
                        await self.log(db, job_id, f"ERROR: Device {wwn} still in use on {node['name']}: {details}", "error")
                        device_in_use = True
                except Exception as e:
                    await self.log(db, job_id, f"Warning: could not check device status on {node['name']}: {e}", "warning")

            if device_in_use:
                await self.log(db, job_id, f"SKIPPING cleanup for {vol_name} - device still in use. Manual cleanup required!", "error")
                all_cleaned = False
                continue

            # Step 2: Remove multipath device from all nodes
            await self.log(db, job_id, f"Cleaning up multipath device {wwn} from all nodes")
            cleanup_success = True
            for node in nodes:
                try:
                    await asyncio.to_thread(self.proxmox.cleanup_multipath_device, node["name"], wwn)
                except Exception as e:
                    await self.log(db, job_id, f"Warning: cleanup on {node['name']} failed: {e}", "warning")
                    cleanup_success = False

            # Step 3: Verify cleanup succeeded - device should not exist on any node
            await self.log(db, job_id, f"Verifying device {wwn} has been removed from all nodes...")
            device_still_exists = False
            for node in nodes:
                try:
                    in_use, details = await asyncio.to_thread(
                        self.proxmox.is_device_in_use, node["name"], wwn
                    )
                    # If device still exists (even if not "in use"), that's a problem
                    if "does not exist" not in details:
                        await self.log(db, job_id, f"Warning: Device {wwn} still present on {node['name']}: {details}", "warning")
                        device_still_exists = True
                except Exception as e:
                    pass  # Error checking is fine - device probably doesn't exist

            if device_still_exists and not cleanup_success:
                await self.log(db, job_id, f"SKIPPING array cleanup for {vol_name} - device not fully removed from hosts", "error")
                all_cleaned = False
                continue

            # Step 4: Only now detach from host group (array side)
            await self.log(db, job_id, f"Detaching {vol_name} from host group {host_group}")
            try:
                await asyncio.to_thread(self.pure.detach_volume_from_host_group, vol_name, host_group)
            except Exception as e:
                await self.log(db, job_id, f"Warning: detach from host group failed: {e}", "warning")

            # Step 5: Delete volume
            await self.log(db, job_id, f"Deleting volume {vol_name}")
            try:
                await asyncio.to_thread(self.pure.delete_volume, vol_name, eradicate=True)
            except Exception as e:
                await self.log(db, job_id, f"Warning: volume deletion failed: {e}", "warning")

            # Step 6: Remove LVM filter for this WWN (cleanup complete)
            if wwn:
                await self.log(db, job_id, f"Removing LVM filter for {wwn}")
                await asyncio.to_thread(self.proxmox.remove_lvm_filter, wwn)

        await self.log(db, job_id, "LUN cleanup complete")
        return all_cleaned

    def start_migration_async(
        self,
        job_id: int,
        target_node: Optional[str],
        target_network: str,
        target_storage: str,
    ) -> asyncio.Task:
        """Start a migration as an async task."""
        task = asyncio.create_task(
            self.run_migration(job_id, target_node, target_network, target_storage)
        )
        self._running_jobs[job_id] = task
        return task

    async def cancel_migration(self, job_id: int) -> bool:
        """Cancel a running migration.

        Handles two cases:
        1. Active running task - cancels the asyncio task and updates status
        2. Stuck job (status=RUNNING but no active task) - just updates the status
        """
        task = self._running_jobs.get(job_id)
        if task and not task.done():
            # Active running task - cancel it
            task.cancel()
            async with async_session_maker() as db:
                await self.update_job(db, job_id, status=JobStatus.CANCELLED)
            return True

        # Check if job is stuck in RUNNING or PENDING status without an active task
        async with async_session_maker() as db:
            result = await db.execute(select(MigrationJob).where(MigrationJob.id == job_id))
            job = result.scalar_one_or_none()

            if not job:
                return False

            if job.status in [JobStatus.RUNNING, JobStatus.PENDING]:
                # Stuck job - update status to cancelled
                await self.update_job(
                    db,
                    job_id,
                    status=JobStatus.CANCELLED,
                    error_message="Migration cancelled by user (job was not actively running)"
                )
                return True

        return False

    async def cleanup_failed_migration(
        self,
        job_id: int,
        delete_volumes: bool = False,
        restart_source_vm: bool = False,
    ) -> bool:
        """Clean up a failed migration.

        - Delete Proxmox VM if created
        - Detach LUNs from host group
        - Remove multipath devices from all nodes
        - Optionally delete cloned volumes
        - Optionally restart source VM
        """
        async with async_session_maker() as db:
            result = await db.execute(select(MigrationJob).where(MigrationJob.id == job_id))
            job = result.scalar_one_or_none()

            if not job:
                return False

            await self.log(db, job_id, "Starting cleanup of failed migration")

            # Get cloned volumes and config
            cloned_volumes = job.cloned_volumes or []
            config = job.config_snapshot or {}
            host_group = get_setting("PURE_PROXMOX_HOST_GROUP", "pure_proxmox_host_group")

            # Step 1: Delete Proxmox VM if it exists
            if job.proxmox_vmid and job.proxmox_node:
                try:
                    await self.log(db, job_id, f"Deleting Proxmox VM {job.proxmox_vmid} on {job.proxmox_node}")
                    await asyncio.to_thread(
                        self.proxmox.delete_vm,
                        job.proxmox_node,
                        job.proxmox_vmid,
                        destroy_disks=False  # Don't destroy the raw LUN mappings
                    )
                except Exception as e:
                    await self.log(db, job_id, f"Warning: VM deletion failed: {e}", "warning")

            # Step 2: Clean up multipath and LUNs
            if cloned_volumes:
                nodes = await asyncio.to_thread(self.proxmox.list_nodes)

                for vol in cloned_volumes:
                    wwn = vol.get("wwn", "")
                    vol_name = vol.get("name", "")

                    if wwn:
                        # Remove multipath device from all nodes
                        await self.log(db, job_id, f"Removing multipath device {wwn} from all nodes")
                        for node in nodes:
                            try:
                                await asyncio.to_thread(
                                    self.proxmox.cleanup_multipath_device,
                                    node["name"],
                                    wwn
                                )
                            except Exception as e:
                                await self.log(db, job_id, f"Warning: multipath cleanup on {node['name']} failed: {e}", "warning")

                    if vol_name:
                        # Detach from host group
                        try:
                            await self.log(db, job_id, f"Detaching {vol_name} from host group {host_group}")
                            await asyncio.to_thread(
                                self.pure.detach_volume_from_host_group,
                                vol_name,
                                host_group
                            )
                        except Exception as e:
                            await self.log(db, job_id, f"Warning: LUN detach failed: {e}", "warning")

                        # Optionally delete volume
                        if delete_volumes:
                            try:
                                await self.log(db, job_id, f"Deleting volume {vol_name}")
                                await asyncio.to_thread(
                                    self.pure.delete_volume,
                                    vol_name,
                                    eradicate=True
                                )
                            except Exception as e:
                                await self.log(db, job_id, f"Warning: volume deletion failed: {e}", "warning")

            # Step 3: Optionally restart source VM
            if restart_source_vm and job.vmware_vm_id:
                try:
                    await self.log(db, job_id, f"Restarting source VMware VM {job.vmware_vm_id}")
                    await asyncio.to_thread(self.vcenter.power_on_vm, job.vmware_vm_id)
                except Exception as e:
                    await self.log(db, job_id, f"Warning: Source VM restart failed: {e}", "warning")

            # Update job status
            await self.log(db, job_id, "Cleanup complete")
            await self.update_job(db, job_id, current_step="Cleanup complete")

            return True

