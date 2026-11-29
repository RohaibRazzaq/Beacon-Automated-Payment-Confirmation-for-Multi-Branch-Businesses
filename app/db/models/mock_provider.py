"""Simulated provider transaction ledger ORM model."""

from datetime import datetime
import uuid

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.time import utc_now
from app.db.base import Base


class MockProviderTransaction(Base):
    """Durable simulated provider ledger mimicking PayFast Pakistan Raast P2M state."""

    __tablename__ = "mock_provider_transactions"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        CheckConstraint(
            "status IN ('pending', 'paid', 'failed', 'expired')",
            name="status_valid",
        ),
        Index(
            "uq_mock_provider_tx_payment_id",
            "provider_key",
            "provider_payment_id",
            unique=True,
            postgresql_where=text("provider_payment_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    provider_key: Mapped[str] = mapped_column(String(32), nullable=False, default="mock")
    merchant_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    branch_code: Mapped[str] = mapped_column(String(32), nullable=False)
    sale_reference: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    session_token: Mapped[str] = mapped_column(String(96), nullable=False)
    provider_qr_id: Mapped[str] = mapped_column(
        String(128), nullable=False, unique=True
    )
    qr_payload: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending"
    )
    provider_payment_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(10), nullable=False, default="PKR")
    paid_amount_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    paid_currency: Mapped[str | None] = mapped_column(String(10), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )
