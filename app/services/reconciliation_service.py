"""Provider status lookup, dropped-webhook recovery, and 6-field comparison."""

from dataclasses import asdict, dataclass
import hashlib
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.adapters.base import (
    NormalizedEventStatus,
    NormalizedPaymentEvent,
    PaymentStatusLookup,
)
from app.adapters.registry import get_provider_adapter
from app.core.config import Settings, get_settings
from app.core.time import format_pkt, format_pkr_minor, utc_now
from app.db.models.payment_event import EventProcessingStatus, PaymentEvent
from app.db.models.sale import Sale, SaleStatus
from app.services.event_stream import sale_event_broker, serialize_sale_state
from app.services.sale_lifecycle import SaleTransitionError, evaluate_payment_event
from app.services.sale_service import SaleNotFoundError, refresh_sale_expiry_if_needed


@dataclass(frozen=True)
class FieldComparison:
    """Single-field comparison between Beacon's stored sale and provider status."""

    field: str
    label: str
    beacon_value: str
    provider_value: str
    matches: bool

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class SaleReconciliationReport:
    """Structured reconciliation and 6-field comparison report for one sale."""

    sale_id: str
    sale_reference: str
    provider_key: str
    provider_mode: str
    provider_found: bool
    provider_status: str
    provider_payment_id: str | None
    beacon_status: str
    reconciled_action: str
    detail: str | None
    mismatches: list[str]
    comparisons: list[FieldComparison]

    def to_dict(self) -> dict[str, object]:
        return {
            "sale_id": self.sale_id,
            "sale_reference": self.sale_reference,
            "provider_key": self.provider_key,
            "provider_mode": self.provider_mode,
            "provider_found": self.provider_found,
            "provider_status": self.provider_status,
            "provider_payment_id": self.provider_payment_id,
            "beacon_status": self.beacon_status,
            "reconciled_action": self.reconciled_action,
            "detail": self.detail,
            "mismatches": list(self.mismatches),
            "comparisons": [item.to_dict() for item in self.comparisons],
        }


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


def _timestamps_match(left, right) -> bool:
    if left is None and right is None:
        return True
    if left is None or right is None:
        return False
    return abs((left - right).total_seconds()) < 1.0


def reconcile_sale_with_provider(
    db: Session,
    *,
    sale_id: uuid.UUID,
    apply_recovery: bool = True,
    settings: Settings | None = None,
) -> SaleReconciliationReport:
    """Query provider payment status, recover dropped webhooks, and compare fields."""
    resolved = settings or get_settings()
    sale = refresh_sale_expiry_if_needed(db, sale_id)
    if sale is None:
        raise SaleNotFoundError(f"Sale '{sale_id}' was not found.")

    adapter = get_provider_adapter(sale.provider_key, resolved, db=db)
    provider_res = adapter.get_payment_status(
        PaymentStatusLookup(
            sale_reference=sale.reference,
            provider_qr_id=sale.provider_qr_id,
            provider_payment_id=sale.provider_payment_id,
            merchant_ref=sale.merchant.provider_merchant_ref if sale.merchant else None,
        )
    )

    if not provider_res.found:
        return SaleReconciliationReport(
            sale_id=str(sale.id),
            sale_reference=sale.reference,
            provider_key=sale.provider_key,
            provider_mode=sale.provider_mode,
            provider_found=False,
            provider_status=provider_res.status.value,
            provider_payment_id=provider_res.provider_payment_id,
            beacon_status=sale.status,
            reconciled_action="not_found",
            detail="Sale record not found at provider.",
            mismatches=[],
            comparisons=[],
        )

    reconciled_action = ""
    detail: str | None = None

    if (
        apply_recovery
        and provider_res.status == NormalizedEventStatus.PAID
        and sale.status != SaleStatus.PAID.value
    ):
        locked_sale = db.scalars(
            select(Sale).where(Sale.id == sale_id).with_for_update()
        ).first()
        assert locked_sale is not None

        now = utc_now()
        if (
            locked_sale.status == SaleStatus.PENDING.value
            and locked_sale.expires_at is not None
            and locked_sale.expires_at <= now
        ):
            locked_sale.status = SaleStatus.EXPIRED.value
            locked_sale.updated_at = now

        synthetic_event_id = (
            f"STATUS-{locked_sale.reference}-"
            f"{provider_res.provider_payment_id or uuid.uuid4().hex[:8]}"
        )
        normalized = NormalizedPaymentEvent(
            provider_key=locked_sale.provider_key,
            provider_event_id=synthetic_event_id,
            provider_payment_id=provider_res.provider_payment_id,
            sale_reference=locked_sale.reference,
            event_type="status_lookup.paid",
            status=NormalizedEventStatus.PAID,
            amount_minor=provider_res.amount_minor,
            currency=provider_res.currency,
            occurred_at=provider_res.paid_at,
            raw_payload=provider_res.raw_response,
        )

        existing_event = db.scalars(
            select(PaymentEvent).where(
                PaymentEvent.provider_key == locked_sale.provider_key,
                PaymentEvent.provider_event_id == synthetic_event_id,
            )
        ).first()
        if (
            existing_event is not None
            and locked_sale.status == SaleStatus.PAID.value
            and locked_sale.provider_payment_id == provider_res.provider_payment_id
        ):
            db.rollback()
            reconciled_action = "matched"
            detail = "Payment already recovered and matched."
        else:
            event_row = existing_event
            if event_row is None:
                event_row = PaymentEvent(
                    merchant_id=locked_sale.merchant_id,
                    sale_id=locked_sale.id,
                    provider_key=locked_sale.provider_key,
                    provider_event_id=synthetic_event_id,
                    provider_payment_id=provider_res.provider_payment_id,
                    sale_reference=locked_sale.reference,
                    event_type="status_lookup.paid",
                    normalized_status=NormalizedEventStatus.PAID.value,
                    amount_minor=provider_res.amount_minor,
                    currency=provider_res.currency,
                    signature_valid=True,
                    raw_headers={"source": "provider_status_api"},
                    raw_body=str(provider_res.raw_response),
                    processing_status=EventProcessingStatus.RECEIVED.value,
                )
                db.add(event_row)

            try:
                decision = evaluate_payment_event(
                    current_status=SaleStatus(locked_sale.status),
                    expected_amount_minor=locked_sale.amount_minor,
                    expected_currency=locked_sale.currency,
                    existing_provider_payment_id=locked_sale.provider_payment_id,
                    event=normalized,
                )
            except SaleTransitionError as exc:
                event_row.processing_status = EventProcessingStatus.FLAGGED_REVIEW.value
                event_row.processing_note = str(exc)
                event_row.processed_at = utc_now()
                db.add(event_row)
                db.commit()
                reconciled_action = "flagged_review"
                detail = str(exc)
            else:
                if decision.should_update:
                    try:
                        with db.begin_nested():
                            locked_sale.status = decision.next_status.value
                            locked_sale.updated_at = utc_now()
                            if decision.next_status == SaleStatus.PAID:
                                locked_sale.provider_payment_id = provider_res.provider_payment_id
                                locked_sale.paid_at = provider_res.paid_at or utc_now()
                            elif decision.next_status == SaleStatus.REVIEW_REQUIRED:
                                locked_sale.review_reason = decision.reason
                            db.add(locked_sale)
                            db.flush()
                    except IntegrityError:
                        conflict_note = (
                            "Duplicate provider payment ID already applied to another sale."
                        )
                        locked_sale.status = SaleStatus.REVIEW_REQUIRED.value
                        locked_sale.provider_payment_id = None
                        locked_sale.paid_at = None
                        locked_sale.review_reason = conflict_note
                        locked_sale.updated_at = utc_now()
                        event_row.processing_status = (
                            EventProcessingStatus.FLAGGED_REVIEW.value
                        )
                        event_row.processing_note = conflict_note
                        event_row.processed_at = utc_now()
                        db.add(locked_sale)
                        db.add(event_row)
                        db.commit()

                        reloaded_conflict = _load_sale_full(db, sale_id)
                        assert reloaded_conflict is not None
                        sale_event_broker.publish(
                            reloaded_conflict.id, serialize_sale_state(reloaded_conflict)
                        )
                        reconciled_action = "flagged_review"
                        detail = conflict_note
                    else:
                        if decision.next_status == SaleStatus.REVIEW_REQUIRED:
                            event_row.processing_status = (
                                EventProcessingStatus.FLAGGED_REVIEW.value
                            )
                            reconciled_action = "flagged_review"
                            detail = decision.reason
                        else:
                            event_row.processing_status = (
                                EventProcessingStatus.PROCESSED.value
                            )
                            reconciled_action = "recovered_paid"
                            detail = "Recovered missing payment confirmation from provider status API."
                        event_row.processing_note = detail
                        event_row.processed_at = utc_now()
                        db.add(event_row)
                        db.commit()

                        reloaded = _load_sale_full(db, sale_id)
                        assert reloaded is not None
                        sale_event_broker.publish(
                            reloaded.id, serialize_sale_state(reloaded)
                        )
                else:
                    if existing_event is None or existing_event.processing_status != EventProcessingStatus.PROCESSED.value:
                        event_row.processing_status = (
                            EventProcessingStatus.IGNORED_DUPLICATE.value
                        )
                        event_row.processing_note = decision.reason
                        event_row.processed_at = utc_now()
                        db.add(event_row)
                        db.commit()
                    else:
                        db.rollback()
                    reconciled_action = (
                        "flagged_review"
                        if locked_sale.status == SaleStatus.REVIEW_REQUIRED.value
                        else "matched"
                    )
                    detail = decision.reason
    elif (
        apply_recovery
        and provider_res.status == NormalizedEventStatus.EXPIRED
        and sale.status == SaleStatus.PENDING.value
    ):
        locked_sale = db.scalars(
            select(Sale).where(Sale.id == sale_id).with_for_update()
        ).first()
        assert locked_sale is not None
        if locked_sale.status == SaleStatus.PENDING.value:
            now = utc_now()
            locked_sale.status = SaleStatus.EXPIRED.value
            locked_sale.updated_at = now
            exp_event_id = f"STATUS-EXP-{locked_sale.reference}"
            existing_exp = db.scalars(
                select(PaymentEvent).where(
                    PaymentEvent.provider_key == locked_sale.provider_key,
                    PaymentEvent.provider_event_id == exp_event_id,
                )
            ).first()
            if existing_exp is None:
                db.add(
                    PaymentEvent(
                        merchant_id=locked_sale.merchant_id,
                        sale_id=locked_sale.id,
                        provider_key=locked_sale.provider_key,
                        provider_event_id=exp_event_id,
                        provider_payment_id=None,
                        sale_reference=locked_sale.reference,
                        event_type="status_lookup.expired",
                        normalized_status=NormalizedEventStatus.EXPIRED.value,
                        amount_minor=provider_res.amount_minor,
                        currency=provider_res.currency,
                        signature_valid=True,
                        raw_headers={"source": "provider_status_api"},
                        raw_body=str(provider_res.raw_response),
                        processing_status=EventProcessingStatus.PROCESSED.value,
                        processing_note="Marked expired based on authoritative provider status.",
                        processed_at=now,
                    )
                )
            db.add(locked_sale)
            db.commit()
            reloaded_exp = _load_sale_full(db, sale_id)
            if reloaded_exp is not None:
                sale_event_broker.publish(reloaded_exp.id, serialize_sale_state(reloaded_exp))
            reconciled_action = "recovered_expired"
            detail = "Marked expired based on authoritative provider status."
        else:
            db.rollback()

    latest = _load_sale_full(db, sale_id)
    assert latest is not None
    provider_branch = str(provider_res.raw_response.get("branch_code") or "—")
    beacon_branch = latest.branch.code if latest.branch is not None else "—"
    provider_amount_str = (
        format_pkr_minor(provider_res.amount_minor)
        if provider_res.amount_minor is not None
        else "—"
    )
    provider_currency_str = provider_res.currency or "—"
    provider_pid_str = provider_res.provider_payment_id or "—"
    beacon_pid_str = latest.provider_payment_id or "—"

    comparisons = [
        FieldComparison(
            field="branch",
            label="Branch",
            beacon_value=beacon_branch,
            provider_value=provider_branch,
            matches=(beacon_branch == provider_branch),
        ),
        FieldComparison(
            field="amount",
            label="Amount",
            beacon_value=format_pkr_minor(latest.amount_minor),
            provider_value=provider_amount_str,
            matches=(provider_res.amount_minor == latest.amount_minor),
        ),
        FieldComparison(
            field="currency",
            label="Currency",
            beacon_value=latest.currency,
            provider_value=provider_currency_str,
            matches=(provider_res.currency == latest.currency),
        ),
        FieldComparison(
            field="status",
            label="Status",
            beacon_value=latest.status,
            provider_value=provider_res.status.value,
            matches=(latest.status == provider_res.status.value),
        ),
        FieldComparison(
            field="provider_payment_id",
            label="Provider Payment ID",
            beacon_value=beacon_pid_str,
            provider_value=provider_pid_str,
            matches=(
                (latest.provider_payment_id or None)
                == (provider_res.provider_payment_id or None)
            ),
        ),
        FieldComparison(
            field="paid_at",
            label="Paid Timestamp (PKT)",
            beacon_value=format_pkt(latest.paid_at),
            provider_value=format_pkt(provider_res.paid_at),
            matches=_timestamps_match(latest.paid_at, provider_res.paid_at),
        ),
    ]
    mismatches = [item.field for item in comparisons if not item.matches]

    if not reconciled_action:
        if mismatches:
            reconciled_action = "mismatch"
            detail = f"Mismatches detected in: {', '.join(mismatches)}."
            if apply_recovery:
                disagree_fingerprint = "|".join(
                    [
                        latest.status,
                        provider_res.status.value,
                        ",".join(mismatches),
                        str(provider_res.provider_payment_id or ""),
                        str(provider_res.amount_minor or ""),
                        str(provider_res.currency or ""),
                    ]
                )
                disagree_hash = hashlib.sha256(
                    disagree_fingerprint.encode("utf-8")
                ).hexdigest()[:16]
                disagree_event_id = f"DISAGREE-{latest.reference}-{disagree_hash}"
                existing_disagree = db.scalars(
                    select(PaymentEvent).where(
                        PaymentEvent.provider_key == latest.provider_key,
                        PaymentEvent.provider_event_id == disagree_event_id,
                    )
                ).first()
                if existing_disagree is None:
                    db.add(
                        PaymentEvent(
                            merchant_id=latest.merchant_id,
                            sale_id=latest.id,
                            provider_key=latest.provider_key,
                            provider_event_id=disagree_event_id,
                            provider_payment_id=provider_res.provider_payment_id,
                            sale_reference=latest.reference,
                            event_type="status_lookup.disagreement",
                            normalized_status=provider_res.status.value,
                            amount_minor=provider_res.amount_minor,
                            currency=provider_res.currency,
                            signature_valid=True,
                            raw_headers={"source": "provider_status_api"},
                            raw_body=str(provider_res.raw_response),
                            processing_status=EventProcessingStatus.FLAGGED_REVIEW.value,
                            processing_note=detail,
                            processed_at=utc_now(),
                        )
                    )
                    try:
                        db.commit()
                    except IntegrityError:
                        db.rollback()
        elif latest.status == SaleStatus.PENDING.value:
            reconciled_action = "pending_both"
            detail = "Both Beacon and provider show payment pending."
        else:
            reconciled_action = "matched"
            detail = "All 6 fields match between Beacon and provider."

    return SaleReconciliationReport(
        sale_id=str(latest.id),
        sale_reference=latest.reference,
        provider_key=latest.provider_key,
        provider_mode=latest.provider_mode,
        provider_found=True,
        provider_status=provider_res.status.value,
        provider_payment_id=provider_res.provider_payment_id,
        beacon_status=latest.status,
        reconciled_action=reconciled_action,
        detail=detail,
        mismatches=mismatches,
        comparisons=comparisons,
    )
