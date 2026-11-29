"""User and UserSession ORM models."""

from datetime import datetime
from enum import StrEnum
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.time import utc_now
from app.db.base import Base


class UserRole(StrEnum):
    """Supported authorization roles."""

    ADMIN = "admin"
    CASHIER = "cashier"


class User(Base):
    """Head-office administrator or branch-bound cashier."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'cashier')", name="role_valid"),
        CheckConstraint(
            "(role = 'cashier' AND branch_id IS NOT NULL) "
            "OR (role = 'admin' AND branch_id IS NULL)",
            name="role_branch_binding",
        ),
        UniqueConstraint("id", "merchant_id", name="uq_users_id_merchant"),
        ForeignKeyConstraint(
            ["branch_id", "merchant_id"],
            ["branches.id", "branches.merchant_id"],
            name="fk_users_branch_same_merchant",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    merchant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("merchants.id", ondelete="CASCADE"), nullable=False
    )
    branch_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    merchant = relationship("Merchant", back_populates="users", overlaps="users")
    branch = relationship(
        "Branch",
        foreign_keys=[branch_id],
        primaryjoin="User.branch_id == Branch.id",
        viewonly=True,
    )
    sessions = relationship(
        "UserSession", back_populates="user", cascade="all, delete-orphan"
    )


class UserSession(Base):
    """Revocable server-side authentication session."""

    __tablename__ = "user_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    user = relationship("User", back_populates="sessions")
