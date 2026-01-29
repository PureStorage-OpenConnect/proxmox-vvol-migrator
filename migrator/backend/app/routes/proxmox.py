"""Proxmox API routes."""
from fastapi import APIRouter, Depends, HTTPException
from typing import List, Dict, Any
import os

from ..auth import get_current_user
from ..database import User
from ..clients import ProxmoxClient
from ..config import settings

router = APIRouter(prefix="/api/proxmox", tags=["proxmox"])


def get_proxmox_client() -> ProxmoxClient:
    """Get Proxmox client instance."""
    # Check os.environ first (updated at runtime) then settings (loaded at startup)
    proxmox_host = os.environ.get("PROXMOX_HOST") or settings.proxmox_host
    if not proxmox_host:
        raise HTTPException(status_code=503, detail="Proxmox not configured")
    return ProxmoxClient()


@router.get("/nodes", response_model=List[Dict[str, Any]])
async def list_nodes(
    current_user: User = Depends(get_current_user),
    proxmox: ProxmoxClient = Depends(get_proxmox_client)
):
    """List all Proxmox nodes with load info."""
    try:
        nodes = proxmox.list_nodes()
        return nodes
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to list nodes: {str(e)}")


@router.get("/nodes/{node}/networks", response_model=List[Dict[str, Any]])
async def list_networks(
    node: str,
    current_user: User = Depends(get_current_user),
    proxmox: ProxmoxClient = Depends(get_proxmox_client)
):
    """List available networks on a node."""
    try:
        networks = proxmox.list_networks(node)
        return networks
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to list networks: {str(e)}")


@router.get("/nodes/{node}/storages", response_model=List[Dict[str, Any]])
async def list_storages(
    node: str,
    current_user: User = Depends(get_current_user),
    proxmox: ProxmoxClient = Depends(get_proxmox_client)
):
    """List available storages on a node."""
    try:
        storages = proxmox.list_storages(node)
        return storages
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to list storages: {str(e)}")


@router.get("/status")
async def proxmox_status(current_user: User = Depends(get_current_user)):
    """Check Proxmox connection status."""
    # Check os.environ first (updated at runtime) then settings (loaded at startup)
    proxmox_host = os.environ.get("PROXMOX_HOST") or settings.proxmox_host
    if not proxmox_host:
        return {"connected": False, "error": "Not configured"}

    try:
        client = ProxmoxClient()
        client.connect()
        nodes = client.list_nodes()
        return {"connected": True, "host": proxmox_host, "node_count": len(nodes)}
    except Exception as e:
        return {"connected": False, "error": str(e)}

