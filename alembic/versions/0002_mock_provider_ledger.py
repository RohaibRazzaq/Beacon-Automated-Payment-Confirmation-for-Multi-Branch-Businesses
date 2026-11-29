"""Add simulated provider ledger table for Day 3 status lookup.

Revision ID: 0002_mock_provider_ledger
Revises: 0001_initial_schema
Create Date: 2026-11-29 18:05:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_mock_provider_ledger"
down_revision: Union[str, Sequence[str], None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "mock_provider_transactions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("provider_key", sa.String(length=32), nullable=False),
        sa.Column("merchant_ref", sa.String(length=128), nullable=True),
        sa.Column("branch_code", sa.String(length=32), nullable=False),
        sa.Column("sale_reference", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("session_token", sa.String(length=96), nullable=False),
        sa.Column("provider_qr_id", sa.String(length=128), nullable=False),
        sa.Column("qr_payload", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("provider_payment_id", sa.String(length=128), nullable=True),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=10), nullable=False),
        sa.Column("paid_amount_minor", sa.BigInteger(), nullable=True),
        sa.Column("paid_currency", sa.String(length=10), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "amount_minor > 0",
            name=op.f("ck_mock_provider_transactions_amount_positive"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'paid', 'failed', 'expired')",
            name=op.f("ck_mock_provider_transactions_status_valid"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mock_provider_transactions")),
        sa.UniqueConstraint(
            "provider_qr_id",
            name=op.f("uq_mock_provider_transactions_provider_qr_id"),
        ),
    )
    op.create_index(
        op.f("ix_mock_provider_transactions_sale_reference"),
        "mock_provider_transactions",
        ["sale_reference"],
        unique=True,
    )
    op.create_index(
        "uq_mock_provider_tx_payment_id",
        "mock_provider_transactions",
        ["provider_key", "provider_payment_id"],
        unique=True,
        postgresql_where=sa.text("provider_payment_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_mock_provider_tx_payment_id",
        table_name="mock_provider_transactions",
    )
    op.drop_index(
        op.f("ix_mock_provider_transactions_sale_reference"),
        table_name="mock_provider_transactions",
    )
    op.drop_table("mock_provider_transactions")
