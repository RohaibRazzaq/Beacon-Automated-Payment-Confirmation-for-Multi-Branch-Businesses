"""Initial Beacon schema.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-11-29 16:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "merchants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("provider_key", sa.String(length=32), nullable=False),
        sa.Column("provider_mode", sa.String(length=16), nullable=False),
        sa.Column("provider_merchant_ref", sa.String(length=128), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "provider_mode IN ('simulated', 'sandbox', 'live')",
            name=op.f("ck_merchants_provider_mode_valid"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_merchants")),
        sa.UniqueConstraint("slug", name=op.f("uq_merchants_slug")),
    )

    op.create_table(
        "branches",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("merchant_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("city", sa.String(length=80), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["merchant_id"],
            ["merchants.id"],
            name=op.f("fk_branches_merchant_id_merchants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_branches")),
        sa.UniqueConstraint("id", "merchant_id", name="uq_branches_id_merchant"),
        sa.UniqueConstraint("merchant_id", "code", name="uq_branches_merchant_code"),
    )

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("merchant_id", sa.Uuid(), nullable=False),
        sa.Column("branch_id", sa.Uuid(), nullable=True),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("full_name", sa.String(length=120), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "role IN ('admin', 'cashier')",
            name=op.f("ck_users_role_valid"),
        ),
        sa.CheckConstraint(
            "(role = 'cashier' AND branch_id IS NOT NULL) "
            "OR (role = 'admin' AND branch_id IS NULL)",
            name=op.f("ck_users_role_branch_binding"),
        ),
        sa.ForeignKeyConstraint(
            ["branch_id", "merchant_id"],
            ["branches.id", "branches.merchant_id"],
            name="fk_users_branch_same_merchant",
        ),
        sa.ForeignKeyConstraint(
            ["merchant_id"],
            ["merchants.id"],
            name=op.f("fk_users_merchant_id_merchants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("id", "merchant_id", name="uq_users_id_merchant"),
        sa.UniqueConstraint("username", name=op.f("uq_users_username")),
    )

    op.create_table(
        "user_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_sessions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_sessions")),
    )
    op.create_index(
        op.f("ix_user_sessions_token_hash"),
        "user_sessions",
        ["token_hash"],
        unique=True,
    )

    op.create_table(
        "sales",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("merchant_id", sa.Uuid(), nullable=False),
        sa.Column("branch_id", sa.Uuid(), nullable=False),
        sa.Column("cashier_id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("provider_key", sa.String(length=32), nullable=False),
        sa.Column("provider_mode", sa.String(length=16), nullable=False),
        sa.Column("provider_qr_id", sa.String(length=128), nullable=True),
        sa.Column("provider_payment_id", sa.String(length=128), nullable=True),
        sa.Column("qr_payload", sa.Text(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("review_reason", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "amount_minor > 0",
            name=op.f("ck_sales_amount_positive"),
        ),
        sa.CheckConstraint(
            "currency = 'PKR'",
            name=op.f("ck_sales_currency_pkr"),
        ),
        sa.CheckConstraint(
            "status != 'paid' OR (paid_at IS NOT NULL AND provider_payment_id IS NOT NULL)",
            name=op.f("ck_sales_paid_requires_evidence"),
        ),
        sa.CheckConstraint(
            "provider_mode IN ('simulated', 'sandbox', 'live')",
            name=op.f("ck_sales_provider_mode_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('creating', 'pending', 'paid', 'expired', "
            "'creation_failed', 'review_required')",
            name=op.f("ck_sales_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["branch_id", "merchant_id"],
            ["branches.id", "branches.merchant_id"],
            name="fk_sales_branch_same_merchant",
        ),
        sa.ForeignKeyConstraint(
            ["cashier_id", "merchant_id"],
            ["users.id", "users.merchant_id"],
            name="fk_sales_cashier_same_merchant",
        ),
        sa.ForeignKeyConstraint(
            ["merchant_id"],
            ["merchants.id"],
            name=op.f("fk_sales_merchant_id_merchants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sales")),
        sa.UniqueConstraint(
            "merchant_id",
            "branch_id",
            "cashier_id",
            "idempotency_key",
            name="uq_sales_idempotency",
        ),
        sa.UniqueConstraint("reference", name=op.f("uq_sales_reference")),
    )
    op.create_index(
        "ix_sales_merchant_branch_created",
        "sales",
        ["merchant_id", "branch_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "uq_sales_provider_payment_id",
        "sales",
        ["provider_key", "merchant_id", "provider_payment_id"],
        unique=True,
        postgresql_where=sa.text("provider_payment_id IS NOT NULL"),
    )
    op.create_index(
        "uq_sales_provider_qr_id",
        "sales",
        ["provider_key", "merchant_id", "provider_qr_id"],
        unique=True,
        postgresql_where=sa.text("provider_qr_id IS NOT NULL"),
    )

    op.create_table(
        "payment_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("merchant_id", sa.Uuid(), nullable=True),
        sa.Column("sale_id", sa.Uuid(), nullable=True),
        sa.Column("provider_key", sa.String(length=32), nullable=False),
        sa.Column("provider_event_id", sa.String(length=128), nullable=False),
        sa.Column("provider_payment_id", sa.String(length=128), nullable=True),
        sa.Column("sale_reference", sa.String(length=64), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("normalized_status", sa.String(length=32), nullable=True),
        sa.Column("amount_minor", sa.BigInteger(), nullable=True),
        sa.Column("currency", sa.String(length=10), nullable=True),
        sa.Column("signature_valid", sa.Boolean(), nullable=False),
        sa.Column(
            "raw_headers",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("raw_body", sa.Text(), nullable=False),
        sa.Column("processing_status", sa.String(length=32), nullable=False),
        sa.Column("processing_note", sa.Text(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "processing_status IN ('received', 'processed', 'ignored_duplicate', "
            "'rejected_signature', 'unmatched', 'flagged_review', 'failed')",
            name=op.f("ck_payment_events_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["merchant_id"],
            ["merchants.id"],
            name=op.f("fk_payment_events_merchant_id_merchants"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["sale_id"],
            ["sales.id"],
            name=op.f("fk_payment_events_sale_id_sales"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payment_events")),
        sa.UniqueConstraint(
            "provider_key",
            "provider_event_id",
            name="uq_payment_events_provider_event_id",
        ),
    )
    op.create_index(
        "ix_payment_events_provider_payment_id",
        "payment_events",
        ["provider_key", "provider_payment_id"],
        unique=False,
    )

    op.create_table(
        "reconciliation_tasks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sale_id", sa.Uuid(), nullable=False),
        sa.Column("task_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "attempt_count >= 0",
            name=op.f("ck_reconciliation_tasks_attempt_count_nonneg"),
        ),
        sa.CheckConstraint(
            "max_attempts > 0",
            name=op.f("ck_reconciliation_tasks_max_attempts_positive"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'exhausted')",
            name=op.f("ck_reconciliation_tasks_status_valid"),
        ),
        sa.CheckConstraint(
            "task_type IN ('process_event', 'poll_status', 'reconcile_creation')",
            name=op.f("ck_reconciliation_tasks_task_type_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["sale_id"],
            ["sales.id"],
            name=op.f("fk_reconciliation_tasks_sale_id_sales"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reconciliation_tasks")),
    )


def downgrade() -> None:
    op.drop_table("reconciliation_tasks")
    op.drop_index("ix_payment_events_provider_payment_id", table_name="payment_events")
    op.drop_table("payment_events")
    op.drop_index("uq_sales_provider_qr_id", table_name="sales")
    op.drop_index("uq_sales_provider_payment_id", table_name="sales")
    op.drop_index("ix_sales_merchant_branch_created", table_name="sales")
    op.drop_table("sales")
    op.drop_index(op.f("ix_user_sessions_token_hash"), table_name="user_sessions")
    op.drop_table("user_sessions")
    op.drop_table("users")
    op.drop_table("branches")
    op.drop_table("merchants")
