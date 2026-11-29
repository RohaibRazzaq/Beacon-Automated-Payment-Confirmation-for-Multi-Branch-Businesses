"""Merchant ORM model."""

from datetime import datetime
from enum import StrEnum
import uuid

from sqlalchemy import Boolean, CheckConstraint, DateTime, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.time import utc_now
from app.db.base import Base


class ProviderMode(StrEnum):
    """Execution mode for a merchant's configured payment provider."""

    SIMULATED = "simulated"
    SANDBOX = "sandbox"
    LIVE = "live"


class Merchant(Base):
    """A multi-branch merchant business sharing one payment provider account."""

    __tablename__ = "merchants"
    __table_args__ = (
        CheckConstraint(
            "provider_mode IN ('simulated', 'sandbox', 'live')",
            name="provider_mode_valid",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    provider_key: Mapped[str] = mapped_column(String(32), nullable=False, default="mock")
    provider_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ProviderMode.SIMULATED.value
    )
    provider_merchant_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    branches = relationship("Branch", back_populates="merchant")
    users = relationship("User", back_populates="merchant")
