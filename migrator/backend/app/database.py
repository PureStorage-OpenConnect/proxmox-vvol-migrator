"""Database configuration and models."""
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy import Column, Integer, String, DateTime, Text, JSON, Enum as SQLEnum
from datetime import datetime
from enum import Enum
from typing import AsyncGenerator

from .config import settings


class Base(DeclarativeBase):
    pass


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    PENDING_APPROVAL = "pending_approval"  # Waiting for user confirmation (e.g., size-matched disks)
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class MigrationJob(Base):
    """Track migration jobs."""
    __tablename__ = "migration_jobs"

    id = Column(Integer, primary_key=True, index=True)
    vm_name = Column(String(255), nullable=False)
    vmware_vm_id = Column(String(255), nullable=False)
    proxmox_vmid = Column(Integer, nullable=True)
    proxmox_node = Column(String(255), nullable=True)
    status = Column(SQLEnum(JobStatus), default=JobStatus.PENDING)
    current_step = Column(String(255), nullable=True)
    progress = Column(Integer, default=0)  # 0-100
    error_message = Column(Text, nullable=True)
    config_snapshot = Column(JSON, nullable=True)  # Store VM config at migration time
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    completed_at = Column(DateTime, nullable=True)
    # For restartable jobs
    completed_steps = Column(JSON, nullable=True)  # List of completed step names
    cloned_volumes = Column(JSON, nullable=True)  # Store cloned volume info for cleanup/resume
    target_storage = Column(String(255), nullable=True)  # Store target storage for resume
    target_network = Column(String(255), nullable=True)  # Store target network for resume
    # For approval workflow (e.g., disk size-matching confirmation)
    pending_approval_data = Column(JSON, nullable=True)  # Store context for pending approval


class JobLog(Base):
    """Log entries for migration jobs."""
    __tablename__ = "job_logs"
    
    id = Column(Integer, primary_key=True, index=True)
    job_id = Column(Integer, nullable=False, index=True)
    timestamp = Column(DateTime, default=datetime.utcnow)
    level = Column(String(20), default="info")  # info, warning, error
    message = Column(Text, nullable=False)


class User(Base):
    """User accounts for authentication."""
    __tablename__ = "users"
    
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(255), unique=True, nullable=False, index=True)
    hashed_password = Column(String(255), nullable=False)
    is_active = Column(Integer, default=1)
    created_at = Column(DateTime, default=datetime.utcnow)


# Create async engine
engine = create_async_engine(settings.database_url, echo=settings.debug)

# Session factory
async_session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Dependency for getting database sessions."""
    async with async_session_maker() as session:
        yield session


async def init_db():
    """Initialize database tables."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

