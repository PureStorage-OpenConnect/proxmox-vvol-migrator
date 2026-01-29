"""Application configuration."""
from pydantic_settings import BaseSettings
from typing import Optional
import os


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""
    
    # App settings
    app_name: str = "Pure vVOL VMware to Proxmox Migrator"
    debug: bool = False
    secret_key: str = "change-this-in-production-use-a-real-secret-key"
    
    # JWT settings
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 480  # 8 hours
    
    # Database
    database_url: str = "sqlite+aiosqlite:///./migrator.db"
    
    # vCenter settings
    vcenter_host: Optional[str] = None
    vcenter_user: Optional[str] = None
    vcenter_password: Optional[str] = None
    vcenter_verify_ssl: bool = False
    
    # Pure Storage settings
    pure_host: Optional[str] = None
    pure_api_token: Optional[str] = None
    pure_verify_ssl: bool = False
    
    # Proxmox settings
    proxmox_host: Optional[str] = None
    proxmox_user: Optional[str] = None
    proxmox_password: Optional[str] = None
    proxmox_verify_ssl: bool = False
    proxmox_ssh_host: Optional[str] = None
    proxmox_ssh_user: str = "root"
    proxmox_ssh_key_path: Optional[str] = None
    proxmox_ssh_password: Optional[str] = None  # SSH password if different from API password

    # Pure host group for Proxmox cluster
    pure_proxmox_host_group: str = "proxmox-cluster"

    # Default Proxmox storage for migration target
    proxmox_target_storage: str = "local-lvm"
    
    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()

