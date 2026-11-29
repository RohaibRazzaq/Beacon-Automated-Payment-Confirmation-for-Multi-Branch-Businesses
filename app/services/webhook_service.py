"""Durable webhook audit persistence, verification, and atomic sale updates."""

from collections.abc import Mapping
from dataclasses import dataclass
import json
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.adapters.base import NormalizedEventStatus
from app.adapters.registry import get_provider_adapter
from app.core.config import Settings, get_settings
from app.core.time import utc_now
from app.db.models.payment_event import EventProcessingStatus, PaymentEvent
from app.db.models.sale import Sale, SaleStatus
from app.services.event_stream import sale_event_broker, serialize_sale_state
from app.services.sale_lifecycle import SaleTransitionError, evaluate_payment_event

_SENSITIVE_HEADERS = {"authorization", "cookie", "set-cookie", "proxy-authorization"}


@dataclass(frozen=True)
class WebhookIngestResult:
    """Result returned by ingesting an incoming provider webhook."""

    http_status: int
    outcome: str
    event_id: str | None
    sale_id: str | None
    sale_status: str | None
    detail: str | None


def _sanitize_headers(headers: Mapping[str, str]) -> dict[str, str]:
    sanitized: dict[str, str] = {}
    for key, value in headers.items():
        lower = key.lower()
        sanitized[lower] = "[REDACTED]" if lower in _SENSITIVE_HEADERS else value
    return sanitized


def _decode_body(raw_body: bytes) -> str:
    return raw_body.decode("utf-8", errors="replace")


def ingest_provider_webhook(
    db: Session,
    *,
    provider_key: str,
    headers: Mapping[str, str],
    raw_body: bytes,
    settings: Settings | None = None,
) -> WebhookIngestResult:
    """Authenticate, durably store, deduplicate, and atomically apply a webhook."""
    resolved = settings or get_settings()
    adapter = get_provider_adapter(provider_key, resolved, db=db)
    header_dict = dict(headers)
    sanitized_headers = _sanitize_headers(header_dict)
    decoded_body = _decode_body(raw_body)

    verification = adapter.verify_webhook(header_dict, raw_body)
    if not verification.valid:
        audit_id = f"INVALID-{uuid.uuid4().hex}"
        db.add(
            PaymentEvent(
                provider_key=adapter.provider_key,
                provider_event_id=audit_id,
                event_type="unauthenticated",
                signature_valid=False,
                raw_headers=sanitized_headers,
                raw_body=decoded_body,
                processing_status=EventProcessingStatus.REJECTED_SIGNATURE.value,
                processing_note=verification.reason,
                processed_at=utc_now(),
            )
        )
        db.commit()
        return WebhookIngestResult(
            http_status=401,
            outcome=EventProcessingStatus.REJECTED_SIGNATURE.value,
            event_id=verification.event_id,
            sale_id=None,
            sale_status=None,
            detail=verification.reason,
        )

    try:
        normalized = adapter.normalize_event(header_dict, raw_body)
    except (json.JSONDecodeError, ValueError, TypeError) as exc:
        malformed_id = verification.event_id or f"MALFORMED-{uuid.uuid4().hex}"
        db.add(
            PaymentEvent(
                provider_key=adapter.provider_key,
                provider_event_id=malformed_id,
                event_type="malformed_payload",
                signature_valid=True,
                raw_headers=sanitized_headers,
                raw_body=decoded_body,
                processing_status=EventProcessingStatus.FAILED.value,
                processing_note=f"Malformed webhook payload: {exc}",
                processed_at=utc_now(),
            )
        )
        db.commit()
        return WebhookIngestResult(
            http_status=400,
            outcome="malformed_payload",
            event_id=malformed_id,
            sale_id=None,
            sale_status=None,
            detail="Malformed webhook JSON payload.",
        )

    provider_event_id = (
        normalized.provider_event_id.strip()
        or (verification.event_id or "").strip()
        or f"EVT-{uuid.uuid4().hex}"
    )

    event_row = PaymentEvent(
        provider_key=adapter.provider_key,
        provider_event_id=provider_event_id,
        provider_payment_id=normalized.provider_payment_id,
        sale_reference=normalized.sale_reference,
        event_type=normalized.event_type,
        normalized_status=normalized.status.value,
        amount_minor=normalized.amount_minor,
        currency=normalized.currency,
        signature_valid=True,
        raw_headers=sanitized_headers,
        raw_body=decoded_body,
        processing_status=EventProcessingStatus.RECEIVED.value,
    )
    db.add(event_row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return WebhookIngestResult(
            http_status=200,
            outcome="duplicate_ignored",
            event_id=provider_event_id,
            sale_id=None,
            sale_status=None,
            detail="Duplicate provider_event_id ignored idempotently.",
        )

    sale: Sale | None = None
    if normalized.sale_reference:
        sale = db.scalars(
            select(Sale)
            .where(
                Sale.provider_key == adapter.provider_key,
                Sale.reference == normalized.sale_reference,
            )
            .with_for_update()
        ).first()

    if sale is None:
        event_row.processing_status = EventProcessingStatus.UNMATCHED.value
        event_row.processing_note = "Unknown sale reference."
        event_row.processed_at = utc_now()
        db.add(event_row)
        db.commit()
        return WebhookIngestResult(
            http_status=200,
            outcome=EventProcessingStatus.UNMATCHED.value,
            event_id=provider_event_id,
            sale_id=None,
            sale_status=None,
            detail="Unknown sale reference.",
        )

    event_row.merchant_id = sale.merchant_id
    event_row.sale_id = sale.id

    now = utc_now()
    if (
        sale.status == SaleStatus.PENDING.value
        and sale.expires_at is not None
        and sale.expires_at <= now
    ):
        sale.status = SaleStatus.EXPIRED.value
        sale.updated_at = now

    try:
        decision = evaluate_payment_event(
            current_status=SaleStatus(sale.status),
            expected_amount_minor=sale.amount_minor,
            expected_currency=sale.currency,
            existing_provider_payment_id=sale.provider_payment_id,
            event=normalized,
        )
    except SaleTransitionError as exc:
        event_row.processing_status = EventProcessingStatus.FLAGGED_REVIEW.value
        event_row.processing_note = str(exc)
        event_row.processed_at = utc_now()
        db.add(event_row)
        db.commit()
        return WebhookIngestResult(
            http_status=200,
            outcome=EventProcessingStatus.FLAGGED_REVIEW.value,
            event_id=provider_event_id,
            sale_id=str(sale.id),
            sale_status=sale.status,
            detail=str(exc),
        )

    if decision.should_update:
        try:
            with db.begin_nested():
                sale.status = decision.next_status.value
                sale.updated_at = utc_now()
                if decision.next_status == SaleStatus.PAID:
                    sale.provider_payment_id = normalized.provider_payment_id
                    sale.paid_at = normalized.occurred_at or utc_now()
                elif decision.next_status == SaleStatus.REVIEW_REQUIRED:
                    sale.review_reason = decision.reason
                db.add(sale)
                db.flush()
        except IntegrityError:
            conflict_note = (
                "Duplicate provider payment ID already applied to another sale."
            )
            sale.status = SaleStatus.REVIEW_REQUIRED.value
            sale.provider_payment_id = None
            sale.paid_at = None
            sale.review_reason = conflict_note
            sale.updated_at = utc_now()
            event_row.processing_status = EventProcessingStatus.FLAGGED_REVIEW.value
            event_row.processing_note = conflict_note
            event_row.processed_at = utc_now()
            db.add(sale)
            db.add(event_row)
            db.commit()

            loaded_conflict = db.scalars(
                select(Sale)
                .options(
                    joinedload(Sale.branch),
                    joinedload(Sale.cashier),
                    joinedload(Sale.merchant),
                )
                .where(Sale.id == sale.id)
            ).one()
            sale_event_broker.publish(
                loaded_conflict.id, serialize_sale_state(loaded_conflict)
            )
            return WebhookIngestResult(
                http_status=200,
                outcome=EventProcessingStatus.FLAGGED_REVIEW.value,
                event_id=provider_event_id,
                sale_id=str(loaded_conflict.id),
                sale_status=loaded_conflict.status,
                detail=conflict_note,
            )

        event_status = (
            EventProcessingStatus.FLAGGED_REVIEW.value
            if decision.next_status == SaleStatus.REVIEW_REQUIRED
            else EventProcessingStatus.PROCESSED.value
        )
        event_row.processing_status = event_status
        event_row.processing_note = decision.reason
        event_row.processed_at = utc_now()
        db.add(event_row)
        db.commit()

        loaded_sale = db.scalars(
            select(Sale)
            .options(
                joinedload(Sale.branch),
                joinedload(Sale.cashier),
                joinedload(Sale.merchant),
            )
            .where(Sale.id == sale.id)
        ).one()
        sale_event_broker.publish(loaded_sale.id, serialize_sale_state(loaded_sale))
        return WebhookIngestResult(
            http_status=200,
            outcome=event_status,
            event_id=provider_event_id,
            sale_id=str(loaded_sale.id),
            sale_status=loaded_sale.status,
            detail=decision.reason,
        )

    event_row.processing_status = EventProcessingStatus.IGNORED_DUPLICATE.value
    event_row.processing_note = decision.reason
    event_row.processed_at = utc_now()
    db.add(event_row)
    db.commit()
    return WebhookIngestResult(
        http_status=200,
        outcome=EventProcessingStatus.IGNORED_DUPLICATE.value,
        event_id=provider_event_id,
        sale_id=str(sale.id),
        sale_status=sale.status,
        detail=decision.reason,
    )
