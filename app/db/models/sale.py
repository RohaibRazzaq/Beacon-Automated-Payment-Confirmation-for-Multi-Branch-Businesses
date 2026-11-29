"""Sale ORM model."""

from datetime import datetime
from enum import StrEnum
import uuid

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.time import utc_now
from app.db.base import Base


class SaleStatus(StrEnum):
    """Lifecycle states of a cashier sale."""

    CREATING = "creating"
    PENDING = "pending"
    PAID = "paid"
    EXPIRED = "expired"
    CREATION_FAILED = "creation_failed"
    REVIEW_REQUIRED = "review_required"


class Sale(Base):
    """A PKR checkout sale tied immutably to a merchant, branch, and cashier."""

    __tablename__ = "sales"
    __table_args__ = (
        ForeignKeyConstraint(
            ["branch_id", "merchant_id"],
            ["branches.id", "branches.merchant_id"],
            name="fk_sales_branch_same_merchant",
        ),
        ForeignKeyConstraint(
            ["cashier_id", "merchant_id"],
            ["users.id", "users.merchant_id"],
            name="fk_sales_cashier_same_merchant",
        ),
        UniqueConstraint(
            "merchant_id",
            "branch_id",
            "cashier_id",
            "idempotency_key",
            name="uq_sales_idempotency",
        ),
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        CheckConstraint("currency = 'PKR'", name="currency_pkr"),
        CheckConstraint(
            "status IN ('creating', 'pending', 'paid', 'expired', "
            "'creation_failed', 'review_required')",
            name="status_valid",
        ),
        CheckConstraint(
            "provider_mode IN ('simulated', 'sandbox', 'live')",
            name="provider_mode_valid",
        ),
        CheckConstraint(
            "status != 'paid' OR (paid_at IS NOT NULL AND provider_payment_id IS NOT NULL)",
            name="paid_requires_evidence",
        ),
        Index(
            "uq_sales_provider_qr_id",
            "provider_key",
            "merchant_id",
            "provider_qr_id",
            unique=True,
            postgresql_where=text("provider_qr_id IS NOT NULL"),
        ),
        Index(
            "uq_sales_provider_payment_id",
            "provider_key",
            "merchant_id",
            "provider_payment_id",
            unique=True,
            postgresql_where=text("provider_payment_id IS NOT NULL"),
        ),
        Index(
            "ix_sales_merchant_branch_created",
            "merchant_id",
            "branch_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    merchant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    cashier_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    reference: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="PKR")
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=SaleStatus.CREATING.value
    )
    provider_key: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_qr_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_payment_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    qr_payload: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    review_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    paid_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    merchant = relationship("Merchant", overlaps="branches,users")
    branch = relationship(
        "Branch",
        foreign_keys=[branch_id],
        primaryjoin="Sale.branch_id == Branch.id",
        viewonly=True,
    )
    cashier = relationship(
        "User",
        foreign_keys=[cashier_id],
        primaryjoin="Sale.cashier_id == User.id",
        viewonly=True,
    )
