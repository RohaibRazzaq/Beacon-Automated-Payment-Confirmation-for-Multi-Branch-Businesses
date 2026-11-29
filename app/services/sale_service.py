"""Idempotent branch sale creation, lookup, and expiry management."""

from decimal import Decimal, InvalidOperation
import secrets
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.adapters.base import QRCreateOutcome, QRCreateRequest, QRCreateResult
from app.adapters.registry import get_provider_adapter
from app.core.config import Settings, get_settings
from app.core.time import utc_now
from app.db.models.merchant import ProviderMode
from app.db.models.reconciliation import ReconciliationTask, ReconciliationTaskType
from app.db.models.sale import Sale, SaleStatus
from app.db.models.user import User, UserRole
from app.services.auth_service import assert_branch_access
from app.services.event_stream import sale_event_broker, serialize_sale_state
from app.services.sale_lifecycle import apply_creation_result

MAX_SALE_AMOUNT_MINOR = 1_000_000_000  # PKR 10,000,000.00


class SaleValidationError(ValueError):
    """Raised when sale input parameters fail validation."""


class SaleIdempotencyConflictError(ValueError):
    """Raised when reusing an idempotency key with a different sale amount."""


class SaleNotFoundError(LookupError):
    """Raised when a requested sale does not exist."""


def parse_pkr_to_minor(raw_amount: str) -> int:
    """Parse a human PKR string (e.g., '2,000.50') into integer paisa cleanly."""
    cleaned = raw_amount.strip().replace(",", "")
    if not cleaned:
        raise SaleValidationError("Please enter a PKR amount.")

    try:
        dec = Decimal(cleaned)
    except InvalidOperation as exc:
        raise SaleValidationError(
            "Enter a valid numeric PKR amount (for example, 2000 or 2000.50)."
        ) from exc

    if not dec.is_finite():
        raise SaleValidationError("Amount must be a finite number.")
    if dec <= 0:
        raise SaleValidationError("Amount must be greater than PKR 0.00.")

    exponent = dec.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        raise SaleValidationError("Amount cannot have more than 2 decimal places.")

    minor = int(dec * 100)
    if minor <= 0 or minor > MAX_SALE_AMOUNT_MINOR:
        raise SaleValidationError(
            "Amount must be between PKR 0.01 and PKR 10,000,000.00."
        )
    return minor


def generate_sale_reference(branch_code: str) -> str:
    """Generate a unique human-readable reference tagged with the branch code."""
    stamp = utc_now().strftime("%y%m%d")
    token = secrets.token_hex(4).upper()
    return f"BCN-{branch_code}-{stamp}-{token}"


def _load_sale_full(db: Session, sale_id: uuid.UUID) -> Sale | None:
    stmt = (
        select(Sale)
        .options(
            joinedload(Sale.branch),
            joinedload(Sale.cashier),
            joinedload(Sale.merchant),
        )
        .where(Sale.id == sale_id)
    )
    return db.scalars(stmt).first()


def _find_by_idempotency(
    db: Session,
    *,
    merchant_id: uuid.UUID,
    branch_id: uuid.UUID,
    cashier_id: uuid.UUID,
    idempotency_key: str,
) -> Sale | None:
    stmt = (
        select(Sale)
        .options(
            joinedload(Sale.branch),
            joinedload(Sale.cashier),
            joinedload(Sale.merchant),
        )
        .where(
            Sale.merchant_id == merchant_id,
            Sale.branch_id == branch_id,
            Sale.cashier_id == cashier_id,
            Sale.idempotency_key == idempotency_key,
        )
    )
    return db.scalars(stmt).first()


def create_branch_sale(
    db: Session,
    *,
    user: User,
    amount_minor: int,
    idempotency_key: str,
    settings: Settings | None = None,
) -> tuple[Sale, bool]:
    """Create a branch sale idempotently and request a dynamic QR from the provider."""
    if user.role != UserRole.CASHIER.value or user.branch_id is None or user.branch is None:
        raise PermissionError("Only branch-bound cashiers can create sales.")

    clean_key = idempotency_key.strip()
    if not clean_key or len(clean_key) > 128:
        raise SaleValidationError("A valid idempotency key (1–128 chars) is required.")
    if amount_minor <= 0 or amount_minor > MAX_SALE_AMOUNT_MINOR:
        raise SaleValidationError(
            "Amount must be between PKR 0.01 and PKR 10,000,000.00."
        )

    existing = _find_by_idempotency(
        db,
        merchant_id=user.merchant_id,
        branch_id=user.branch_id,
        cashier_id=user.id,
        idempotency_key=clean_key,
    )
    if existing is not None:
        if existing.amount_minor != amount_minor:
            raise SaleIdempotencyConflictError(
                "This sale request key was already used for a different amount. "
                "Start a fresh sale before submitting."
            )
        return existing, False

    resolved = settings or get_settings()
    merchant = user.merchant
    branch = user.branch
    now = utc_now()

    sale = Sale(
        merchant_id=user.merchant_id,
        branch_id=user.branch_id,
        cashier_id=user.id,
        reference=generate_sale_reference(branch.code),
        idempotency_key=clean_key,
        amount_minor=amount_minor,
        currency="PKR",
        status=SaleStatus.CREATING.value,
        provider_key=merchant.provider_key,
        provider_mode=merchant.provider_mode,
        created_at=now,
        updated_at=now,
    )
    db.add(sale)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raced = _find_by_idempotency(
            db,
            merchant_id=user.merchant_id,
            branch_id=user.branch_id,
            cashier_id=user.id,
            idempotency_key=clean_key,
        )
        if raced is not None:
            if raced.amount_minor != amount_minor:
                raise SaleIdempotencyConflictError(
                    "This sale request key was already used for a different amount."
                )
            return raced, False
        raise

    try:
        adapter = get_provider_adapter(merchant.provider_key, resolved, db=db)
        qr_request = QRCreateRequest(
            sale_reference=sale.reference,
            idempotency_key=clean_key,
            amount_minor=amount_minor,
            currency="PKR",
            merchant_ref=merchant.provider_merchant_ref,
            branch_code=branch.code,
            branch_name=branch.name,
            expiry_minutes=resolved.sale_default_expiry_minutes,
        )
        qr_result = adapter.create_dynamic_qr(qr_request)
    except Exception as exc:
        qr_result = QRCreateResult(
            outcome=QRCreateOutcome.AMBIGUOUS,
            provider_qr_id=None,
            qr_payload=None,
            expires_at=None,
            raw_response={"error": str(exc)},
            error_message=f"Provider QR creation error: {exc}",
        )

    decision = apply_creation_result(SaleStatus.CREATING, qr_result)
    sale.status = decision.next_status.value
    sale.updated_at = utc_now()

    if decision.next_status == SaleStatus.PENDING:
        sale.provider_qr_id = qr_result.provider_qr_id
        sale.qr_payload = qr_result.qr_payload
        sale.expires_at = qr_result.expires_at
    elif decision.next_status == SaleStatus.CREATION_FAILED:
        sale.failure_reason = decision.reason
    elif decision.next_status == SaleStatus.REVIEW_REQUIRED:
        sale.review_reason = decision.reason
        db.add(
            ReconciliationTask(
                sale_id=sale.id,
                task_type=ReconciliationTaskType.RECONCILE_CREATION.value,
            )
        )

    db.add(sale)
    db.commit()

    loaded = _load_sale_full(db, sale.id)
    assert loaded is not None
    sale_event_broker.publish(loaded.id, serialize_sale_state(loaded))
    return loaded, True


def refresh_sale_expiry_if_needed(db: Session, sale_id: uuid.UUID) -> Sale | None:
    """Transition a pending sale to expired locally once its QR deadline passes."""
    sale = _load_sale_full(db, sale_id)
    if sale is None:
        return None

    now = utc_now()
    if (
        sale.status == SaleStatus.PENDING.value
        and sale.expires_at is not None
        and sale.expires_at <= now
    ):
        locked = db.scalars(
            select(Sale).where(Sale.id == sale_id).with_for_update()
        ).first()
        if (
            locked is not None
            and locked.status == SaleStatus.PENDING.value
            and locked.expires_at is not None
            and locked.expires_at <= utc_now()
        ):
            locked.status = SaleStatus.EXPIRED.value
            locked.updated_at = utc_now()
            db.add(locked)
            db.commit()
            refreshed = _load_sale_full(db, sale_id)
            if refreshed is not None:
                sale_event_broker.publish(refreshed.id, serialize_sale_state(refreshed))
            return refreshed
        db.rollback()
        return _load_sale_full(db, sale_id)

    return sale


def get_sale_for_user(
    db: Session, *, user: User, sale_id: uuid.UUID
) -> Sale:
    """Load a sale with expiry refresh and enforce merchant/branch access control."""
    sale = refresh_sale_expiry_if_needed(db, sale_id)
    if sale is None:
        raise SaleNotFoundError(f"Sale '{sale_id}' was not found.")
    assert_branch_access(user, sale.branch_id, sale.merchant_id)
    return sale


def list_branch_sales(
    db: Session,
    *,
    merchant_id: uuid.UUID,
    branch_id: uuid.UUID,
    limit: int = 20,
) -> list[Sale]:
    """List recent sales belonging strictly to one branch."""
    stmt = (
        select(Sale)
        .options(
            joinedload(Sale.branch),
            joinedload(Sale.cashier),
            joinedload(Sale.merchant),
        )
        .where(
            Sale.merchant_id == merchant_id,
            Sale.branch_id == branch_id,
        )
        .order_by(Sale.created_at.desc())
        .limit(limit)
    )
    rows = list(db.scalars(stmt).all())
    now = utc_now()
    refreshed_rows: list[Sale] = []
    for row in rows:
        if (
            row.status == SaleStatus.PENDING.value
            and row.expires_at is not None
            and row.expires_at <= now
        ):
            updated = refresh_sale_expiry_if_needed(db, row.id)
            refreshed_rows.append(updated or row)
        else:
            refreshed_rows.append(row)
    return refreshed_rows


def list_simulated_sales(
    db: Session, *, merchant_id: uuid.UUID, limit: int = 25
) -> list[Sale]:
    """List recent simulated-mode sales across all branches for simulator controls."""
    stmt = (
        select(Sale)
        .options(
            joinedload(Sale.branch),
            joinedload(Sale.cashier),
            joinedload(Sale.merchant),
        )
        .where(
            Sale.merchant_id == merchant_id,
            Sale.provider_mode == ProviderMode.SIMULATED.value,
        )
        .order_by(Sale.created_at.desc())
        .limit(limit)
    )
    return list(db.scalars(stmt).all())
