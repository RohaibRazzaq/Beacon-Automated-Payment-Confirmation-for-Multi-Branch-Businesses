"""ReconciliationTask ORM model."""

from datetime import datetime
from enum import StrEnum
import uuid

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.time import utc_now
from app.db.base import Base


class ReconciliationTaskType(StrEnum):
    """Types of durable background reconciliation work."""

    PROCESS_EVENT = "process_event"
    POLL_STATUS = "poll_status"
    RECONCILE_CREATION = "reconcile_creation"


class ReconciliationTaskStatus(StrEnum):
    """Execution states of a reconciliation task."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    EXHAUSTED = "exhausted"


class ReconciliationTask(Base):
    """Durable DB-backed queue item for bounded retry and status lookup."""

    __tablename__ = "reconciliation_tasks"
    __table_args__ = (
        CheckConstraint("attempt_count >= 0", name="attempt_count_nonneg"),
        CheckConstraint("max_attempts > 0", name="max_attempts_positive"),
        CheckConstraint(
            "task_type IN ('process_event', 'poll_status', 'reconcile_creation')",
            name="task_type_valid",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'exhausted')",
            name="status_valid",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    sale_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("sales.id", ondelete="CASCADE"), nullable=False
    )
    task_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ReconciliationTaskStatus.QUEUED.value
    )
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    next_run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )
