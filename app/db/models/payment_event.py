"""PaymentEvent ORM model."""

from datetime import datetime
from enum import StrEnum
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.time import utc_now
from app.db.base import Base


class EventProcessingStatus(StrEnum):
    """Processing status of a stored incoming payment event."""

    RECEIVED = "received"
    PROCESSED = "processed"
    IGNORED_DUPLICATE = "ignored_duplicate"
    REJECTED_SIGNATURE = "rejected_signature"
    UNMATCHED = "unmatched"
    FLAGGED_REVIEW = "flagged_review"
    FAILED = "failed"


class PaymentEvent(Base):
    """Durable audit log of raw incoming provider webhooks and callbacks."""

    __tablename__ = "payment_events"
    __table_args__ = (
        UniqueConstraint(
            "provider_key",
            "provider_event_id",
            name="uq_payment_events_provider_event_id",
        ),
        Index(
            "ix_payment_events_provider_payment_id",
            "provider_key",
            "provider_payment_id",
        ),
        CheckConstraint(
            "processing_status IN ('received', 'processed', 'ignored_duplicate', "
            "'rejected_signature', 'unmatched', 'flagged_review', 'failed')",
            name="status_valid",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    merchant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("merchants.id", ondelete="SET NULL"), nullable=True
    )
    sale_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("sales.id", ondelete="SET NULL"), nullable=True
    )
    provider_key: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_payment_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    sale_reference: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    normalized_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    amount_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(10), nullable=True)
    signature_valid: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    raw_headers: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    raw_body: Mapped[str] = mapped_column(Text, nullable=False)
    processing_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=EventProcessingStatus.RECEIVED.value
    )
    processing_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
