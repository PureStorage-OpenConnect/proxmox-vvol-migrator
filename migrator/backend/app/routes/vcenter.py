"""vCenter API routes."""
from fastapi import APIRouter, Depends, HTTPException
from typing import List, Dict, Any
import os

from ..auth import get_current_user
from ..database import User
from ..clients import VCenterClient
from ..config import settings

router = APIRouter(prefix="/api/vcenter", tags=["vcenter"])


def get_vcenter_client() -> VCenterClient:
    """Get vCenter client instance."""
    # Check os.environ first (updated at runtime) then settings (loaded at startup)
    vcenter_host = os.environ.get("VCENTER_HOST") or settings.vcenter_host
    if not vcenter_host:
        raise HTTPException(status_code=503, detail="vCenter not configured")
    return VCenterClient()


@router.get("/vms", response_model=List[Dict[str, Any]])
async def list_vms_with_vvols(
    current_user: User = Depends(get_current_user),
    vcenter: VCenterClient = Depends(get_vcenter_client)
):
    """List all VMs with vVol datastores."""
    try:
        vms = vcenter.list_vms_with_vvols()
        return vms
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to list VMs: {str(e)}")
    finally:
        vcenter.disconnect()


@router.get("/vms/{moid}", response_model=Dict[str, Any])
async def get_vm(
    moid: str,
    current_user: User = Depends(get_current_user),
    vcenter: VCenterClient = Depends(get_vcenter_client)
):
    """Get details for a specific VM."""
    try:
        vm = vcenter.get_vm_by_moid(moid)
        if not vm:
            raise HTTPException(status_code=404, detail="VM not found")
        return vm
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to get VM: {str(e)}")
    finally:
        vcenter.disconnect()


@router.post("/vms/{moid}/shutdown")
async def shutdown_vm(
    moid: str,
    force: bool = False,
    current_user: User = Depends(get_current_user),
    vcenter: VCenterClient = Depends(get_vcenter_client)
):
    """Shutdown a VM."""
    try:
        success = vcenter.shutdown_vm(moid, force=force)
        return {"success": success}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to shutdown VM: {str(e)}")
    finally:
        vcenter.disconnect()


@router.get("/status")
async def vcenter_status(current_user: User = Depends(get_current_user)):
    """Check vCenter connection status."""
    # Check os.environ first (updated at runtime) then settings (loaded at startup)
    vcenter_host = os.environ.get("VCENTER_HOST") or settings.vcenter_host
    if not vcenter_host:
        return {"connected": False, "error": "Not configured"}

    try:
        client = VCenterClient()
        client.connect()
        client.disconnect()
        return {"connected": True, "host": vcenter_host}
    except Exception as e:
        return {"connected": False, "error": str(e)}


@router.get("/vms/{moid}/vvol-info", response_model=List[Dict[str, Any]])
async def get_vm_vvol_info(
    moid: str,
    current_user: User = Depends(get_current_user),
    vcenter: VCenterClient = Depends(get_vcenter_client)
):
    """Get detailed vVol storage information for a VM (for debugging/discovery)."""
    try:
        vvol_info = vcenter.get_vvol_storage_info(moid)
        return vvol_info
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to get vVol info: {str(e)}")
    finally:
        vcenter.disconnect()

