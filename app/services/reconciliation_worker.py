"""Durable database-backed reconciliation worker, retry backoff, and creation recovery."""

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import uuid

from sqlalchemy import exists, select
from sqlalchemy.orm import Session, joinedload

from app.adapters.base import (
    NormalizedEventStatus,
    PaymentStatusLookup,
    QRCreateOutcome,
    QRCreateRequest,
    QRCreateResult,
)
from app.adapters.registry import get_provider_adapter
from app.core.config import Settings, get_settings
from app.core.time import utc_now
from app.db.models.reconciliation import (
    ReconciliationTask,
    ReconciliationTaskStatus,
    ReconciliationTaskType,
)
from app.db.models.sale import Sale, SaleStatus
from app.services.event_stream import sale_event_broker, serialize_sale_state
from app.services.reconciliation_service import (
    SaleReconciliationReport,
    reconcile_sale_with_provider,
)
from app.services.sale_lifecycle import apply_creation_reconciliation
from app.services.sale_service import SaleNotFoundError


@dataclass(frozen=True)
class CreationReconciliationResult:
    """Outcome of resolving an ambiguous QR creation response against the provider."""

    sale_id: str
    sale_reference: str
    action: str
    sale_status: str
    detail: str | None
    created_new_at_provider: bool

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class DisagreementRecord:
    """Recorded discrepancy between Beacon and the provider during a sweep."""

    sale_id: str
    sale_reference: str
    branch_code: str
    beacon_status: str
    provider_status: str
    mismatches: list[str]
    detail: str | None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class WorkerSweepResult:
    """Bounded summary returned by running a reconciliation worker batch or sweep."""

    recovered_stale_tasks: int = 0
    enqueued_tasks: int = 0
    processed_tasks: int = 0
    recovered_paid: int = 0
    recovered_creation: int = 0
    recovered_expired: int = 0
    flagged_review: int = 0
    mismatches_count: int = 0
    matched: int = 0
    pending_requeued: int = 0
    error_requeued: int = 0
    exhausted: int = 0
    disagreements: list[DisagreementRecord] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "recovered_stale_tasks": self.recovered_stale_tasks,
            "enqueued_tasks": self.enqueued_tasks,
            "processed_tasks": self.processed_tasks,
            "recovered_paid": self.recovered_paid,
            "recovered_creation": self.recovered_creation,
            "recovered_expired": self.recovered_expired,
            "flagged_review": self.flagged_review,
            "mismatches_count": self.mismatches_count,
            "matched": self.matched,
            "pending_requeued": self.pending_requeued,
            "error_requeued": self.error_requeued,
            "exhausted": self.exhausted,
            "disagreements": [item.to_dict() for item in self.disagreements],
        }


def compute_backoff_seconds(
    attempt_count: int, *, base_seconds: int = 5, max_seconds: int = 300
) -> int:
    """Compute bounded exponential backoff in seconds for retry scheduling."""
    clean_base = max(1, base_seconds)
    clean_max = max(clean_base, max_seconds)
    clean_attempt = max(1, attempt_count)
    delay = clean_base * (2 ** (clean_attempt - 1))
    return min(clean_max, delay)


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


def _parse_iso_datetime(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    val = raw.strip()
    if val.endswith("Z"):
        val = val[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(val)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def enqueue_reconciliation_task(
    db: Session,
    *,
    sale_id: uuid.UUID,
    task_type: ReconciliationTaskType,
    max_attempts: int = 5,
    delay_seconds: int = 0,
) -> tuple[ReconciliationTask, bool]:
    """Queue a bounded reconciliation task if no active task of that type exists."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1.")

    existing = db.scalars(
        select(ReconciliationTask).where(
            ReconciliationTask.sale_id == sale_id,
            ReconciliationTask.task_type == task_type.value,
            ReconciliationTask.status.in_(
                [
                    ReconciliationTaskStatus.QUEUED.value,
                    ReconciliationTaskStatus.RUNNING.value,
                ]
            ),
        )
    ).first()
    if existing is not None:
        return existing, False

    now = utc_now()
    task = ReconciliationTask(
        sale_id=sale_id,
        task_type=task_type.value,
        status=ReconciliationTaskStatus.QUEUED.value,
        attempt_count=0,
        max_attempts=max_attempts,
        next_run_at=now + timedelta(seconds=max(0, delay_seconds)),
        created_at=now,
        updated_at=now,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task, True


def recover_stale_running_tasks(
    db: Session,
    *,
    stale_after_seconds: int = 60,
    merchant_id: uuid.UUID | None = None,
) -> int:
    """Reclaim orphaned 'running' tasks after a worker crash or process restart."""
    now = utc_now()
    cutoff = now - timedelta(seconds=max(0, stale_after_seconds))
    stmt = select(ReconciliationTask).where(
        ReconciliationTask.status == ReconciliationTaskStatus.RUNNING.value,
        ReconciliationTask.updated_at <= cutoff,
    )
    if merchant_id is not None:
        stmt = stmt.where(
            ReconciliationTask.sale_id.in_(
                select(Sale.id).where(Sale.merchant_id == merchant_id)
            )
        )
    stmt = stmt.with_for_update(skip_locked=True)

    stale_tasks = list(db.scalars(stmt).all())
    if not stale_tasks:
        db.rollback()
        return 0

    for task in stale_tasks:
        if task.attempt_count >= task.max_attempts:
            task.status = ReconciliationTaskStatus.EXHAUSTED.value
            task.last_error = "Worker interrupted after reaching max attempts."
        else:
            task.status = ReconciliationTaskStatus.QUEUED.value
            task.next_run_at = now
            task.last_error = "Recovered stale running task after worker restart."
        task.updated_at = now
        db.add(task)

    db.commit()
    return len(stale_tasks)


def enqueue_outstanding_reconciliation_tasks(
    db: Session,
    *,
    merchant_id: uuid.UUID | None = None,
    min_age_seconds: int = 0,
    max_attempts: int = 5,
    limit: int = 100,
) -> int:
    """Enqueue bounded tasks for unresolved creations and outstanding sales."""
    if limit <= 0:
        return 0

    cutoff = utc_now() - timedelta(seconds=max(0, min_age_seconds))
    enqueued = 0

    # 1. Ambiguous QR creations missing provider_qr_id
    active_or_exhausted_creation = exists().where(
        ReconciliationTask.sale_id == Sale.id,
        ReconciliationTask.task_type == ReconciliationTaskType.RECONCILE_CREATION.value,
        (
            ReconciliationTask.status.in_(
                [
                    ReconciliationTaskStatus.QUEUED.value,
                    ReconciliationTaskStatus.RUNNING.value,
                ]
            )
            | (
                (ReconciliationTask.status == ReconciliationTaskStatus.EXHAUSTED.value)
                & (ReconciliationTask.updated_at >= Sale.updated_at)
            )
        ),
    )
    creation_stmt = select(Sale).where(
        Sale.status.in_([SaleStatus.CREATING.value, SaleStatus.REVIEW_REQUIRED.value]),
        Sale.provider_qr_id.is_(None),
        Sale.created_at <= cutoff,
        ~active_or_exhausted_creation,
    )
    if merchant_id is not None:
        creation_stmt = creation_stmt.where(Sale.merchant_id == merchant_id)
    creation_stmt = creation_stmt.order_by(Sale.created_at.asc()).limit(limit)

    for sale in db.scalars(creation_stmt).all():
        _, created = enqueue_reconciliation_task(
            db,
            sale_id=sale.id,
            task_type=ReconciliationTaskType.RECONCILE_CREATION,
            max_attempts=max_attempts,
        )
        if created:
            enqueued += 1

    remaining = limit - enqueued
    if remaining <= 0:
        return enqueued

    # 2. Outstanding sales that already have a QR (pending always until resolved/exhausted;
    # expired/review_required only once per sale state change)
    skip_poll_exists = exists().where(
        ReconciliationTask.sale_id == Sale.id,
        ReconciliationTask.task_type == ReconciliationTaskType.POLL_STATUS.value,
        (
            ReconciliationTask.status.in_(
                [
                    ReconciliationTaskStatus.QUEUED.value,
                    ReconciliationTaskStatus.RUNNING.value,
                ]
            )
            | (
                ReconciliationTask.status.in_(
                    [
                        ReconciliationTaskStatus.COMPLETED.value,
                        ReconciliationTaskStatus.EXHAUSTED.value,
                    ]
                )
                & (ReconciliationTask.updated_at >= Sale.updated_at)
                & (
                    Sale.status.in_(
                        [SaleStatus.EXPIRED.value, SaleStatus.REVIEW_REQUIRED.value]
                    )
                    | (ReconciliationTask.status == ReconciliationTaskStatus.EXHAUSTED.value)
                )
            )
        ),
    )
    poll_stmt = select(Sale).where(
        Sale.status.in_(
            [
                SaleStatus.PENDING.value,
                SaleStatus.EXPIRED.value,
                SaleStatus.REVIEW_REQUIRED.value,
            ]
        ),
        Sale.provider_qr_id.is_not(None),
        Sale.created_at <= cutoff,
        ~skip_poll_exists,
    )
    if merchant_id is not None:
        poll_stmt = poll_stmt.where(Sale.merchant_id == merchant_id)
    poll_stmt = poll_stmt.order_by(Sale.created_at.asc()).limit(remaining)

    for sale in db.scalars(poll_stmt).all():
        _, created = enqueue_reconciliation_task(
            db,
            sale_id=sale.id,
            task_type=ReconciliationTaskType.POLL_STATUS,
            max_attempts=max_attempts,
        )
        if created:
            enqueued += 1

    return enqueued


def reconcile_ambiguous_creation(
    db: Session,
    *,
    sale_id: uuid.UUID,
    settings: Settings | None = None,
) -> CreationReconciliationResult:
    """Reconcile ambiguous QR creation via provider lookup before retrying creation."""
    resolved = settings or get_settings()
    sale = _load_sale_full(db, sale_id)
    if sale is None:
        raise SaleNotFoundError(f"Sale '{sale_id}' was not found.")

    if sale.provider_qr_id is not None or sale.status not in (
        SaleStatus.CREATING.value,
        SaleStatus.REVIEW_REQUIRED.value,
    ):
        return CreationReconciliationResult(
            sale_id=str(sale.id),
            sale_reference=sale.reference,
            action="already_resolved",
            sale_status=sale.status,
            detail="Sale creation is already resolved.",
            created_new_at_provider=False,
        )

    adapter = get_provider_adapter(sale.provider_key, resolved, db=db)
    lookup_res = adapter.get_payment_status(
        PaymentStatusLookup(
            sale_reference=sale.reference,
            provider_qr_id=None,
            provider_payment_id=sale.provider_payment_id,
            merchant_ref=sale.merchant.provider_merchant_ref if sale.merchant else None,
        )
    )

    if lookup_res.found:
        raw = lookup_res.raw_response or {}
        found_qr_id = raw.get("provider_qr_id")
        found_qr_payload = raw.get("qr_payload")
        parsed_expires = _parse_iso_datetime(raw.get("expires_at"))
        if parsed_expires is None:
            parsed_expires = sale.created_at + timedelta(
                minutes=resolved.sale_default_expiry_minutes
            )

        if not found_qr_id:
            locked = db.scalars(
                select(Sale).where(Sale.id == sale_id).with_for_update()
            ).first()
            assert locked is not None
            note = "Provider found transaction without provider_qr_id during creation recovery."
            if locked.provider_qr_id is None and locked.status == SaleStatus.CREATING.value:
                locked.status = SaleStatus.REVIEW_REQUIRED.value
                locked.review_reason = note
                locked.updated_at = utc_now()
                db.add(locked)
                db.commit()
            else:
                db.rollback()
            latest = _load_sale_full(db, sale_id)
            assert latest is not None
            return CreationReconciliationResult(
                sale_id=str(latest.id),
                sale_reference=latest.reference,
                action="ambiguous_retry",
                sale_status=latest.status,
                detail=note,
                created_new_at_provider=False,
            )

        synthetic_created = QRCreateResult(
            outcome=QRCreateOutcome.CREATED,
            provider_qr_id=str(found_qr_id),
            qr_payload=str(found_qr_payload) if found_qr_payload else None,
            expires_at=parsed_expires,
            raw_response=raw,
        )
        locked = db.scalars(
            select(Sale).where(Sale.id == sale_id).with_for_update()
        ).first()
        assert locked is not None
        if locked.provider_qr_id is not None or locked.status not in (
            SaleStatus.CREATING.value,
            SaleStatus.REVIEW_REQUIRED.value,
        ):
            db.rollback()
            latest = _load_sale_full(db, sale_id)
            assert latest is not None
            return CreationReconciliationResult(
                sale_id=str(latest.id),
                sale_reference=latest.reference,
                action="already_resolved",
                sale_status=latest.status,
                detail="Sale creation resolved concurrently.",
                created_new_at_provider=False,
            )

        decision = apply_creation_reconciliation(
            current_status=SaleStatus(locked.status),
            existing_provider_qr_id=locked.provider_qr_id,
            result=synthetic_created,
        )
        locked.status = decision.next_status.value
        locked.provider_qr_id = synthetic_created.provider_qr_id
        locked.qr_payload = synthetic_created.qr_payload
        locked.expires_at = synthetic_created.expires_at
        locked.review_reason = None
        locked.updated_at = utc_now()
        db.add(locked)
        db.commit()

        recovered = _load_sale_full(db, sale_id)
        assert recovered is not None
        sale_event_broker.publish(recovered.id, serialize_sale_state(recovered))

        detail_msg = "Recovered existing QR from provider status without duplicate creation."
        if lookup_res.status in (
            NormalizedEventStatus.PAID,
            NormalizedEventStatus.EXPIRED,
        ) or (
            recovered.expires_at is not None and recovered.expires_at <= utc_now()
        ):
            report = reconcile_sale_with_provider(
                db, sale_id=sale_id, apply_recovery=True, settings=resolved
            )
            detail_msg = f"{detail_msg} Follow-up check: {report.reconciled_action}."

        latest = _load_sale_full(db, sale_id)
        assert latest is not None
        return CreationReconciliationResult(
            sale_id=str(latest.id),
            sale_reference=latest.reference,
            action="recovered_from_provider",
            sale_status=latest.status,
            detail=detail_msg,
            created_new_at_provider=False,
        )

    # Provider confirmed not found -> safe to retry creation using original idempotency_key
    assert sale.merchant is not None and sale.branch is not None
    qr_request = QRCreateRequest(
        sale_reference=sale.reference,
        idempotency_key=sale.idempotency_key,
        amount_minor=sale.amount_minor,
        currency=sale.currency,
        merchant_ref=sale.merchant.provider_merchant_ref,
        branch_code=sale.branch.code,
        branch_name=sale.branch.name,
        expiry_minutes=resolved.sale_default_expiry_minutes,
    )
    try:
        retry_result = adapter.create_dynamic_qr(qr_request)
    except Exception as exc:
        retry_result = QRCreateResult(
            outcome=QRCreateOutcome.AMBIGUOUS,
            provider_qr_id=None,
            qr_payload=None,
            expires_at=None,
            raw_response={"error": str(exc)},
            error_message=f"Retry QR creation error: {exc}",
        )

    locked = db.scalars(
        select(Sale).where(Sale.id == sale_id).with_for_update()
    ).first()
    assert locked is not None
    if locked.provider_qr_id is not None or locked.status not in (
        SaleStatus.CREATING.value,
        SaleStatus.REVIEW_REQUIRED.value,
    ):
        db.rollback()
        latest = _load_sale_full(db, sale_id)
        assert latest is not None
        return CreationReconciliationResult(
            sale_id=str(latest.id),
            sale_reference=latest.reference,
            action="already_resolved",
            sale_status=latest.status,
            detail="Sale creation resolved concurrently.",
            created_new_at_provider=False,
        )

    decision = apply_creation_reconciliation(
        current_status=SaleStatus(locked.status),
        existing_provider_qr_id=locked.provider_qr_id,
        result=retry_result,
    )
    now = utc_now()
    locked.status = decision.next_status.value
    locked.updated_at = now
    if decision.next_status == SaleStatus.PENDING:
        locked.provider_qr_id = retry_result.provider_qr_id
        locked.qr_payload = retry_result.qr_payload
        locked.expires_at = retry_result.expires_at
        locked.review_reason = None
        action = "retried_created"
        created_new = True
        detail_msg = "Recreated QR after verifying absent at provider using original idempotency key."
    elif decision.next_status == SaleStatus.CREATION_FAILED:
        locked.failure_reason = decision.reason
        locked.review_reason = None
        action = "rejected"
        created_new = False
        detail_msg = decision.reason
    else:
        locked.review_reason = decision.reason
        action = "ambiguous_retry"
        created_new = False
        detail_msg = decision.reason

    db.add(locked)
    db.commit()

    latest = _load_sale_full(db, sale_id)
    assert latest is not None
    if decision.next_status in (SaleStatus.PENDING, SaleStatus.CREATION_FAILED):
        sale_event_broker.publish(latest.id, serialize_sale_state(latest))

    return CreationReconciliationResult(
        sale_id=str(latest.id),
        sale_reference=latest.reference,
        action=action,
        sale_status=latest.status,
        detail=detail_msg,
        created_new_at_provider=created_new,
    )


def _branch_code_for_sale(db: Session, sale_id: uuid.UUID) -> str:
    sale = _load_sale_full(db, sale_id)
    if sale is not None and sale.branch is not None:
        return sale.branch.code
    return "—"


def _append_disagreement(
    disagreements: list[DisagreementRecord],
    db: Session,
    sale_id: uuid.UUID,
    report: SaleReconciliationReport,
) -> None:
    if not report.mismatches:
        return
    disagreements.append(
        DisagreementRecord(
            sale_id=report.sale_id,
            sale_reference=report.sale_reference,
            branch_code=_branch_code_for_sale(db, sale_id),
            beacon_status=report.beacon_status,
            provider_status=report.provider_status,
            mismatches=list(report.mismatches),
            detail=report.detail,
        )
    )


def process_due_reconciliation_tasks(
    db: Session,
    *,
    merchant_id: uuid.UUID | None = None,
    batch_size: int = 25,
    settings: Settings | None = None,
    backoff_base_seconds: int = 5,
    backoff_max_seconds: int = 300,
) -> WorkerSweepResult:
    """Claim due reconciliation tasks atomically and process up to batch_size items."""
    if batch_size <= 0:
        return WorkerSweepResult()

    resolved = settings or get_settings()
    claim_now = utc_now()
    claim_stmt = select(ReconciliationTask).where(
        ReconciliationTask.status == ReconciliationTaskStatus.QUEUED.value,
        ReconciliationTask.next_run_at <= claim_now,
    )
    if merchant_id is not None:
        claim_stmt = claim_stmt.where(
            ReconciliationTask.sale_id.in_(
                select(Sale.id).where(Sale.merchant_id == merchant_id)
            )
        )
    claim_stmt = (
        claim_stmt.order_by(ReconciliationTask.next_run_at.asc())
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )

    claimed_tasks = list(db.scalars(claim_stmt).all())
    if not claimed_tasks:
        db.rollback()
        return WorkerSweepResult()

    claimed_ids: list[uuid.UUID] = []
    for task in claimed_tasks:
        task.status = ReconciliationTaskStatus.RUNNING.value
        task.attempt_count += 1
        task.updated_at = claim_now
        db.add(task)
        claimed_ids.append(task.id)
    db.commit()

    processed_tasks = 0
    recovered_paid = 0
    recovered_creation = 0
    recovered_expired = 0
    flagged_review = 0
    mismatches_count = 0
    matched = 0
    pending_requeued = 0
    error_requeued = 0
    exhausted = 0
    disagreements: list[DisagreementRecord] = []

    for task_id in claimed_ids:
        task = db.get(ReconciliationTask, task_id)
        if task is None:
            continue
        processed_tasks += 1

        try:
            if task.task_type == ReconciliationTaskType.RECONCILE_CREATION.value:
                res = reconcile_ambiguous_creation(
                    db, sale_id=task.sale_id, settings=resolved
                )
                task = db.get(ReconciliationTask, task_id)
                assert task is not None
                now = utc_now()
                if res.action in ("recovered_from_provider", "retried_created"):
                    task.status = ReconciliationTaskStatus.COMPLETED.value
                    task.last_error = res.detail
                    recovered_creation += 1
                    if res.sale_status == SaleStatus.PAID.value:
                        recovered_paid += 1
                    elif res.sale_status == SaleStatus.REVIEW_REQUIRED.value:
                        flagged_review += 1
                elif res.action in ("rejected", "already_resolved"):
                    task.status = ReconciliationTaskStatus.COMPLETED.value
                    task.last_error = res.detail
                else:
                    task.last_error = res.detail
                    if task.attempt_count >= task.max_attempts:
                        task.status = ReconciliationTaskStatus.EXHAUSTED.value
                        exhausted += 1
                    else:
                        delay = compute_backoff_seconds(
                            task.attempt_count,
                            base_seconds=backoff_base_seconds,
                            max_seconds=backoff_max_seconds,
                        )
                        task.status = ReconciliationTaskStatus.QUEUED.value
                        task.next_run_at = now + timedelta(seconds=delay)
                        error_requeued += 1
                task.updated_at = now
                db.add(task)
                db.commit()

            elif task.task_type == ReconciliationTaskType.POLL_STATUS.value:
                report = reconcile_sale_with_provider(
                    db, sale_id=task.sale_id, apply_recovery=True, settings=resolved
                )
                task = db.get(ReconciliationTask, task_id)
                assert task is not None
                now = utc_now()
                if report.reconciled_action == "recovered_paid":
                    task.status = ReconciliationTaskStatus.COMPLETED.value
                    task.last_error = report.detail
                    recovered_paid += 1
                elif report.reconciled_action == "recovered_expired":
                    task.status = ReconciliationTaskStatus.COMPLETED.value
                    task.last_error = report.detail
                    recovered_expired += 1
                elif report.reconciled_action == "flagged_review":
                    task.status = ReconciliationTaskStatus.COMPLETED.value
                    task.last_error = report.detail
                    flagged_review += 1
                    _append_disagreement(disagreements, db, task.sale_id, report)
                elif report.reconciled_action == "mismatch":
                    task.status = ReconciliationTaskStatus.COMPLETED.value
                    task.last_error = report.detail
                    mismatches_count += 1
                    _append_disagreement(disagreements, db, task.sale_id, report)
                elif report.reconciled_action == "matched":
                    task.status = ReconciliationTaskStatus.COMPLETED.value
                    task.last_error = None
                    matched += 1
                else:
                    if task.attempt_count >= task.max_attempts:
                        task.status = ReconciliationTaskStatus.EXHAUSTED.value
                        task.last_error = (
                            "Bounded status checks exhausted while sale remained unresolved."
                        )
                        exhausted += 1
                    else:
                        delay = compute_backoff_seconds(
                            task.attempt_count,
                            base_seconds=backoff_base_seconds,
                            max_seconds=backoff_max_seconds,
                        )
                        task.status = ReconciliationTaskStatus.QUEUED.value
                        task.next_run_at = now + timedelta(seconds=delay)
                        task.last_error = report.detail
                        pending_requeued += 1
                task.updated_at = now
                db.add(task)
                db.commit()

            else:
                now = utc_now()
                task.status = ReconciliationTaskStatus.COMPLETED.value
                task.last_error = f"No-op for task type '{task.task_type}'."
                task.updated_at = now
                db.add(task)
                db.commit()

        except Exception as exc:
            db.rollback()
            task = db.get(ReconciliationTask, task_id)
            if task is None:
                continue
            now = utc_now()
            task.last_error = str(exc)
            if task.attempt_count >= task.max_attempts:
                task.status = ReconciliationTaskStatus.EXHAUSTED.value
                exhausted += 1
            else:
                delay = compute_backoff_seconds(
                    task.attempt_count,
                    base_seconds=backoff_base_seconds,
                    max_seconds=backoff_max_seconds,
                )
                task.status = ReconciliationTaskStatus.QUEUED.value
                task.next_run_at = now + timedelta(seconds=delay)
                error_requeued += 1
            task.updated_at = now
            db.add(task)
            db.commit()

    return WorkerSweepResult(
        recovered_stale_tasks=0,
        enqueued_tasks=0,
        processed_tasks=processed_tasks,
        recovered_paid=recovered_paid,
        recovered_creation=recovered_creation,
        recovered_expired=recovered_expired,
        flagged_review=flagged_review,
        mismatches_count=mismatches_count,
        matched=matched,
        pending_requeued=pending_requeued,
        error_requeued=error_requeued,
        exhausted=exhausted,
        disagreements=disagreements,
    )


def run_merchant_reconciliation_sweep(
    db: Session,
    *,
    merchant_id: uuid.UUID | None = None,
    stale_after_seconds: int = 60,
    batch_size: int = 50,
    max_attempts: int = 5,
    settings: Settings | None = None,
    backoff_base_seconds: int = 5,
) -> WorkerSweepResult:
    """Run one full bounded recovery pass: stale tasks -> enqueue -> process due."""
    recovered_stale = recover_stale_running_tasks(
        db,
        stale_after_seconds=stale_after_seconds,
        merchant_id=merchant_id,
    )
    enqueued = enqueue_outstanding_reconciliation_tasks(
        db,
        merchant_id=merchant_id,
        min_age_seconds=0,
        max_attempts=max_attempts,
        limit=batch_size,
    )
    batch = process_due_reconciliation_tasks(
        db,
        merchant_id=merchant_id,
        batch_size=batch_size,
        settings=settings,
        backoff_base_seconds=backoff_base_seconds,
    )
    return WorkerSweepResult(
        recovered_stale_tasks=recovered_stale,
        enqueued_tasks=enqueued,
        processed_tasks=batch.processed_tasks,
        recovered_paid=batch.recovered_paid,
        recovered_creation=batch.recovered_creation,
        recovered_expired=batch.recovered_expired,
        flagged_review=batch.flagged_review,
        mismatches_count=batch.mismatches_count,
        matched=batch.matched,
        pending_requeued=batch.pending_requeued,
        error_requeued=batch.error_requeued,
        exhausted=batch.exhausted,
        disagreements=batch.disagreements,
    )
