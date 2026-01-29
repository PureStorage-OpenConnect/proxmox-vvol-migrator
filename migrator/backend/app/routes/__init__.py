# API Routes
from .auth import router as auth_router
from .vcenter import router as vcenter_router
from .proxmox import router as proxmox_router
from .migration import router as migration_router
from .settings import router as settings_router

__all__ = ["auth_router", "vcenter_router", "proxmox_router", "migration_router", "settings_router"]

