"""Settings API routes."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional
import os

from ..auth import get_current_user
from ..database import User
from ..config import settings

router = APIRouter(prefix="/api/settings", tags=["settings"])


class ConnectionSettings(BaseModel):
    vcenter_host: Optional[str] = None
    vcenter_user: Optional[str] = None
    vcenter_password: Optional[str] = None
    
    pure_host: Optional[str] = None
    pure_api_token: Optional[str] = None
    
    proxmox_host: Optional[str] = None
    proxmox_user: Optional[str] = None
    proxmox_password: Optional[str] = None
    
    pure_proxmox_host_group: Optional[str] = None
    proxmox_target_storage: Optional[str] = None


class ConnectionStatus(BaseModel):
    vcenter: dict
    pure: dict
    proxmox: dict


def get_env_value(key: str) -> Optional[str]:
    """Get value from os.environ (updated at runtime) or settings (loaded at startup)."""
    return os.environ.get(key.upper()) or getattr(settings, key.lower(), None)


@router.get("/connections", response_model=ConnectionStatus)
async def get_connection_status(current_user: User = Depends(get_current_user)):
    """Get connection status for all external services."""
    from ..clients import VCenterClient, PureStorageClient, ProxmoxClient

    vcenter_host = get_env_value("VCENTER_HOST")
    pure_host = get_env_value("PURE_HOST")
    proxmox_host = get_env_value("PROXMOX_HOST")

    status = {
        "vcenter": {"configured": bool(vcenter_host), "connected": False, "host": vcenter_host or ""},
        "pure": {"configured": bool(pure_host), "connected": False, "host": pure_host or ""},
        "proxmox": {"configured": bool(proxmox_host), "connected": False, "host": proxmox_host or ""},
    }

    # Test vCenter
    if vcenter_host:
        try:
            client = VCenterClient()
            client.connect()
            client.disconnect()
            status["vcenter"]["connected"] = True
        except Exception as e:
            status["vcenter"]["error"] = str(e)

    # Test Pure
    if pure_host:
        try:
            client = PureStorageClient()
            client.connect()
            status["pure"]["connected"] = True
        except Exception as e:
            status["pure"]["error"] = str(e)

    # Test Proxmox
    if proxmox_host:
        try:
            client = ProxmoxClient()
            client.connect()
            status["proxmox"]["connected"] = True
        except Exception as e:
            status["proxmox"]["error"] = str(e)

    return status


@router.get("/current")
async def get_current_settings(current_user: User = Depends(get_current_user)):
    """Get current settings values (without passwords)."""
    return {
        "vcenter": {
            "host": get_env_value("VCENTER_HOST") or "",
            "username": get_env_value("VCENTER_USER") or "",
        },
        "pure": {
            "host": get_env_value("PURE_HOST") or "",
            "host_group": get_env_value("PURE_PROXMOX_HOST_GROUP") or "",
        },
        "proxmox": {
            "host": get_env_value("PROXMOX_HOST") or "",
            "username": get_env_value("PROXMOX_USER") or "",
            "ssh_host": get_env_value("PROXMOX_SSH_HOST") or "",
            "ssh_user": get_env_value("PROXMOX_SSH_USER") or "",
            # ssh_password is never returned - always require re-entry for security
        },
    }


@router.post("/connections")
async def update_connections(
    conn_settings: ConnectionSettings,
    current_user: User = Depends(get_current_user)
):
    """Update connection settings (writes to .env file)."""
    env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), ".env")
    
    # Read existing .env or create new
    env_lines = []
    if os.path.exists(env_path):
        with open(env_path, "r") as f:
            env_lines = f.readlines()
    
    # Update or add settings
    settings_dict = conn_settings.model_dump(exclude_none=True)
    
    for key, value in settings_dict.items():
        env_key = key.upper()
        found = False
        for i, line in enumerate(env_lines):
            if line.startswith(f"{env_key}="):
                env_lines[i] = f"{env_key}={value}\n"
                found = True
                break
        if not found:
            env_lines.append(f"{env_key}={value}\n")
    
    # Write back
    with open(env_path, "w") as f:
        f.writelines(env_lines)
    
    return {"success": True, "message": "Settings updated. Restart the server to apply changes."}


@router.get("/defaults")
async def get_defaults(current_user: User = Depends(get_current_user)):
    """Get default settings."""
    return {
        "pure_proxmox_host_group": settings.pure_proxmox_host_group,
        "proxmox_target_storage": settings.proxmox_target_storage,
    }


class VCenterSettings(BaseModel):
    host: str
    username: str
    password: str


class PureSettings(BaseModel):
    host: str
    api_token: str
    host_group: Optional[str] = None


class ProxmoxSettings(BaseModel):
    host: str
    username: str
    password: str
    ssh_host: Optional[str] = None
    ssh_user: Optional[str] = None
    ssh_password: Optional[str] = None  # SSH password if different from API password


def update_env_file(updates: dict):
    """Update .env file with new values."""
    env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), ".env")

    env_lines = []
    if os.path.exists(env_path):
        with open(env_path, "r") as f:
            env_lines = f.readlines()

    for key, value in updates.items():
        if value is None or value == '':
            continue
        env_key = key.upper()
        found = False
        for i, line in enumerate(env_lines):
            if line.startswith(f"{env_key}="):
                env_lines[i] = f"{env_key}={value}\n"
                found = True
                break
        if not found:
            env_lines.append(f"{env_key}={value}\n")

    with open(env_path, "w") as f:
        f.writelines(env_lines)

    # Reload settings
    for key, value in updates.items():
        if value:
            os.environ[key.upper()] = value


@router.post("/vcenter")
async def save_vcenter(
    vcenter_settings: VCenterSettings,
    current_user: User = Depends(get_current_user)
):
    """Save vCenter connection settings."""
    update_env_file({
        "vcenter_host": vcenter_settings.host,
        "vcenter_user": vcenter_settings.username,
        "vcenter_password": vcenter_settings.password,
    })
    return {"success": True}


@router.post("/pure")
async def save_pure(
    pure_settings: PureSettings,
    current_user: User = Depends(get_current_user)
):
    """Save Pure Storage connection settings."""
    update_env_file({
        "pure_host": pure_settings.host,
        "pure_api_token": pure_settings.api_token,
        "pure_proxmox_host_group": pure_settings.host_group,
    })
    return {"success": True}


@router.get("/pure/host-groups")
async def get_pure_host_groups(current_user: User = Depends(get_current_user)):
    """Get list of host groups from Pure Storage."""
    from ..clients import PureStorageClient

    pure_host = get_env_value("PURE_HOST")
    if not pure_host:
        return {"host_groups": [], "error": "Pure Storage not configured"}

    try:
        client = PureStorageClient()
        client.connect()
        host_groups = client.list_host_groups()
        return {"host_groups": host_groups}
    except Exception as e:
        return {"host_groups": [], "error": str(e)}


@router.post("/proxmox")
async def save_proxmox(
    proxmox_settings: ProxmoxSettings,
    current_user: User = Depends(get_current_user)
):
    """Save Proxmox connection settings."""
    updates = {
        "proxmox_host": proxmox_settings.host,
        "proxmox_user": proxmox_settings.username,
        "proxmox_password": proxmox_settings.password,
        "proxmox_ssh_host": proxmox_settings.ssh_host,
        "proxmox_ssh_user": proxmox_settings.ssh_user,
    }
    # Only update ssh_password if provided (not empty)
    if proxmox_settings.ssh_password:
        updates["proxmox_ssh_password"] = proxmox_settings.ssh_password
    update_env_file(updates)
    return {"success": True}

