"""Beacon simulator adapter mimicking a Raast P2M dynamic QR + webhook flow.

IMPORTANT: Signature headers and payload formats in this module belong strictly
to Beacon's local simulator contract and MUST NEVER be treated as PayFast
Pakistan's or Safepay's real API/webhook specification.
"""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.base import (
    NormalizedEventStatus,
    NormalizedPaymentEvent,
    PaymentStatusLookup,
    ProviderAdapter,
    ProviderPaymentStatusResult,
    QRCreateOutcome,
    QRCreateRequest,
    QRCreateResult,
    WebhookVerificationResult,
)
from app.core.time import utc_now
from app.db.models.merchant import ProviderMode
from app.db.models.mock_provider import MockProviderTransaction

MOCK_HEADER_EVENT_ID = "X-Beacon-Mock-Event-Id"
MOCK_HEADER_TIMESTAMP = "X-Beacon-Mock-Timestamp"
MOCK_HEADER_SIGNATURE = "X-Beacon-Mock-Signature"
MAX_WEBHOOK_SKEW_SECONDS = 300
_VALID_MOCK_TX_STATUSES = {"pending", "paid", "failed", "expired"}


def _get_header_ci(headers: dict[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def _parse_timestamp(raw_value: str) -> datetime | None:
    value = raw_value.strip()
    if not value:
        return None
    try:
        epoch = float(value)
        return datetime.fromtimestamp(epoch, tz=timezone.utc)
    except ValueError:
        pass
    try:
        normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            return None
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def sign_mock_webhook(
    raw_body: bytes,
    secret: str,
    event_id: str,
    timestamp: str | None = None,
) -> dict[str, str]:
    """Produce Beacon simulator webhook authentication headers for tests and tooling."""
    ts = timestamp if timestamp is not None else str(int(utc_now().timestamp()))
    body_text = raw_body.decode("utf-8")
    message = f"{ts}.{body_text}".encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return {
        MOCK_HEADER_EVENT_ID: event_id,
        MOCK_HEADER_TIMESTAMP: ts,
        MOCK_HEADER_SIGNATURE: f"sha256={digest}",
    }


def record_simulated_provider_outcome(
    db: Session,
    *,
    sale_reference: str,
    status: str,
    provider_payment_id: str | None = None,
    paid_amount_minor: int | None = None,
    paid_currency: str | None = None,
    occurred_at: datetime | None = None,
) -> MockProviderTransaction | None:
    """Record a simulated customer payment or state change in the provider ledger."""
    clean_status = status.strip().lower()
    if clean_status not in _VALID_MOCK_TX_STATUSES:
        raise ValueError(f"Unsupported simulated provider status: {status!r}")

    row = db.scalars(
        select(MockProviderTransaction).where(
            MockProviderTransaction.sale_reference == sale_reference
        )
    ).first()
    if row is None:
        return None

    now = utc_now()
    row.status = clean_status
    row.updated_at = now
    if clean_status == "paid":
        row.provider_payment_id = provider_payment_id
        row.paid_amount_minor = (
            paid_amount_minor if paid_amount_minor is not None else row.amount_minor
        )
        row.paid_currency = (paid_currency or row.currency).upper()
        row.paid_at = occurred_at or now
    else:
        if provider_payment_id is not None:
            row.provider_payment_id = provider_payment_id
        row.paid_at = None

    db.add(row)
    db.commit()
    db.refresh(row)
    return row


class MockProviderAdapter(ProviderAdapter):
    """Simulated provider mirroring PayFast Pakistan's 2-step Raast P2M flow."""

    def __init__(self, webhook_secret: str, db: Session | None = None) -> None:
        self._webhook_secret = webhook_secret
        self._db = db

    @property
    def provider_key(self) -> str:
        return "mock"

    @property
    def provider_mode(self) -> ProviderMode:
        return ProviderMode.SIMULATED

    def issue_simulated_session_token(self, request: QRCreateRequest) -> str:
        """Simulate PayFast Pakistan's Step 1 token tied to reference and amount."""
        return f"SIMTOK-{uuid4().hex[:16].upper()}"

    def create_dynamic_qr(self, request: QRCreateRequest) -> QRCreateResult:
        """Create a clearly marked simulated dynamic Raast-style QR payload."""
        if request.currency != "PKR":
            return QRCreateResult(
                outcome=QRCreateOutcome.REJECTED,
                provider_qr_id=None,
                qr_payload=None,
                expires_at=None,
                raw_response={"simulated": True, "error": "unsupported_currency"},
                error_message="Only PKR currency is supported.",
            )
        if request.amount_minor <= 0 or request.expiry_minutes <= 0:
            return QRCreateResult(
                outcome=QRCreateOutcome.REJECTED,
                provider_qr_id=None,
                qr_payload=None,
                expires_at=None,
                raw_response={"simulated": True, "error": "invalid_amount_or_expiry"},
                error_message="Amount and expiry minutes must be positive.",
            )

        if self._db is not None:
            existing = self._db.scalars(
                select(MockProviderTransaction).where(
                    MockProviderTransaction.sale_reference == request.sale_reference
                )
            ).first()
            if existing is None and request.idempotency_key:
                existing = self._db.scalars(
                    select(MockProviderTransaction).where(
                        MockProviderTransaction.provider_key == self.provider_key,
                        MockProviderTransaction.branch_code == request.branch_code,
                        MockProviderTransaction.idempotency_key == request.idempotency_key,
                    )
                ).first()
            if existing is not None:
                return QRCreateResult(
                    outcome=QRCreateOutcome.CREATED,
                    provider_qr_id=existing.provider_qr_id,
                    qr_payload=existing.qr_payload,
                    expires_at=existing.expires_at,
                    raw_response={
                        "simulated": True,
                        "flow": "raast_p2m_mimic",
                        "simulated_session_token": existing.session_token,
                        "provider_qr_id": existing.provider_qr_id,
                        "reference": existing.sale_reference,
                        "amount_minor": existing.amount_minor,
                        "currency": existing.currency,
                        "branch_code": existing.branch_code,
                    },
                )

        session_token = self.issue_simulated_session_token(request)
        provider_qr_id = f"MOCKQR-{uuid4().hex[:12].upper()}"
        amount_pkr = f"{request.amount_minor / 100:.2f}"
        qr_payload = (
            f"BEACON-SIMULATED-RAAST"
            f"|REF={request.sale_reference}"
            f"|AMT={amount_pkr}"
            f"|CUR=PKR"
            f"|BR={request.branch_code}"
        )
        expires_at = utc_now() + timedelta(minutes=request.expiry_minutes)

        if self._db is not None:
            self._db.add(
                MockProviderTransaction(
                    provider_key=self.provider_key,
                    merchant_ref=request.merchant_ref,
                    branch_code=request.branch_code,
                    sale_reference=request.sale_reference,
                    idempotency_key=request.idempotency_key,
                    session_token=session_token,
                    provider_qr_id=provider_qr_id,
                    qr_payload=qr_payload,
                    status="pending",
                    amount_minor=request.amount_minor,
                    currency=request.currency,
                    expires_at=expires_at,
                )
            )
            self._db.flush()

        return QRCreateResult(
            outcome=QRCreateOutcome.CREATED,
            provider_qr_id=provider_qr_id,
            qr_payload=qr_payload,
            expires_at=expires_at,
            raw_response={
                "simulated": True,
                "flow": "raast_p2m_mimic",
                "simulated_session_token": session_token,
                "provider_qr_id": provider_qr_id,
                "reference": request.sale_reference,
                "amount_minor": request.amount_minor,
                "currency": "PKR",
                "branch_code": request.branch_code,
            },
        )

    def verify_webhook(
        self, headers: dict[str, str], raw_body: bytes
    ) -> WebhookVerificationResult:
        """Verify Beacon simulator HMAC-SHA256 signature and timestamp freshness."""
        event_id = _get_header_ci(headers, MOCK_HEADER_EVENT_ID)
        ts_raw = _get_header_ci(headers, MOCK_HEADER_TIMESTAMP)
        signature = _get_header_ci(headers, MOCK_HEADER_SIGNATURE)

        if not event_id or not event_id.strip():
            return WebhookVerificationResult(
                valid=False,
                reason="Missing X-Beacon-Mock-Event-Id header.",
                event_id=None,
                timestamp=None,
            )
        if not ts_raw:
            return WebhookVerificationResult(
                valid=False,
                reason="Missing X-Beacon-Mock-Timestamp header.",
                event_id=event_id.strip(),
                timestamp=None,
            )
        if not signature or not signature.startswith("sha256="):
            return WebhookVerificationResult(
                valid=False,
                reason="Missing or malformed X-Beacon-Mock-Signature header.",
                event_id=event_id.strip(),
                timestamp=None,
            )

        parsed_ts = _parse_timestamp(ts_raw)
        if parsed_ts is None:
            return WebhookVerificationResult(
                valid=False,
                reason="Invalid X-Beacon-Mock-Timestamp format.",
                event_id=event_id.strip(),
                timestamp=None,
            )

        skew_seconds = abs((utc_now() - parsed_ts).total_seconds())
        if skew_seconds > MAX_WEBHOOK_SKEW_SECONDS:
            return WebhookVerificationResult(
                valid=False,
                reason="Webhook timestamp outside allowed 300-second window.",
                event_id=event_id.strip(),
                timestamp=parsed_ts,
            )

        try:
            body_text = raw_body.decode("utf-8")
        except UnicodeDecodeError:
            return WebhookVerificationResult(
                valid=False,
                reason="Webhook body is not valid UTF-8.",
                event_id=event_id.strip(),
                timestamp=parsed_ts,
            )

        expected_sig = (
            "sha256="
            + hmac.new(
                self._webhook_secret.encode("utf-8"),
                f"{ts_raw}.{body_text}".encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
        )
        if not hmac.compare_digest(signature.strip(), expected_sig):
            return WebhookVerificationResult(
                valid=False,
                reason="Webhook signature mismatch.",
                event_id=event_id.strip(),
                timestamp=parsed_ts,
            )

        return WebhookVerificationResult(
            valid=True,
            reason=None,
            event_id=event_id.strip(),
            timestamp=parsed_ts,
        )

    def normalize_event(
        self, headers: dict[str, str], raw_body: bytes
    ) -> NormalizedPaymentEvent:
        """Normalize a simulated JSON webhook event into internal DTO shape."""
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
        event_id = (
            payload.get("event_id")
            or _get_header_ci(headers, MOCK_HEADER_EVENT_ID)
            or ""
        )
        event_type = str(payload.get("event_type") or "unknown")
        raw_status = str(payload.get("status") or event_type).lower()

        status_map = {
            "payment.paid": NormalizedEventStatus.PAID,
            "payment.succeeded": NormalizedEventStatus.PAID,
            "paid": NormalizedEventStatus.PAID,
            "success": NormalizedEventStatus.PAID,
            "completed": NormalizedEventStatus.PAID,
            "payment.pending": NormalizedEventStatus.PENDING,
            "pending": NormalizedEventStatus.PENDING,
            "payment.failed": NormalizedEventStatus.FAILED,
            "failed": NormalizedEventStatus.FAILED,
            "rejected": NormalizedEventStatus.FAILED,
            "payment.expired": NormalizedEventStatus.EXPIRED,
            "expired": NormalizedEventStatus.EXPIRED,
        }
        status = status_map.get(raw_status) or status_map.get(
            event_type.lower(), NormalizedEventStatus.UNKNOWN
        )

        raw_amount = payload.get("amount_minor")
        amount_minor = int(raw_amount) if isinstance(raw_amount, int) else None
        raw_currency = payload.get("currency")
        currency = str(raw_currency).upper() if raw_currency else None

        occurred_at: datetime | None = None
        if isinstance(payload.get("occurred_at"), str):
            occurred_at = _parse_timestamp(payload["occurred_at"])

        return NormalizedPaymentEvent(
            provider_key=self.provider_key,
            provider_event_id=str(event_id),
            provider_payment_id=(
                str(payload["provider_payment_id"])
                if payload.get("provider_payment_id")
                else None
            ),
            sale_reference=(
                str(payload["sale_reference"])
                if payload.get("sale_reference")
                else None
            ),
            event_type=event_type,
            status=status,
            amount_minor=amount_minor,
            currency=currency,
            occurred_at=occurred_at,
            raw_payload=payload,
        )

    def get_payment_status(
        self, lookup: PaymentStatusLookup
    ) -> ProviderPaymentStatusResult:
        """Query the durable simulated provider ledger for authoritative status."""
        if self._db is None:
            return ProviderPaymentStatusResult(
                found=False,
                status=NormalizedEventStatus.UNKNOWN,
                provider_payment_id=lookup.provider_payment_id,
                amount_minor=None,
                currency=None,
                paid_at=None,
                raw_response={
                    "simulated": True,
                    "note": "no database session supplied for ledger lookup",
                    "sale_reference": lookup.sale_reference,
                },
            )

        row = self._db.scalars(
            select(MockProviderTransaction).where(
                MockProviderTransaction.provider_key == self.provider_key,
                MockProviderTransaction.sale_reference == lookup.sale_reference,
            )
        ).first()
        if row is None and lookup.provider_qr_id:
            row = self._db.scalars(
                select(MockProviderTransaction).where(
                    MockProviderTransaction.provider_key == self.provider_key,
                    MockProviderTransaction.provider_qr_id == lookup.provider_qr_id,
                )
            ).first()
        if row is None and lookup.provider_payment_id:
            row = self._db.scalars(
                select(MockProviderTransaction).where(
                    MockProviderTransaction.provider_key == self.provider_key,
                    MockProviderTransaction.provider_payment_id == lookup.provider_payment_id,
                )
            ).first()

        if row is None:
            return ProviderPaymentStatusResult(
                found=False,
                status=NormalizedEventStatus.UNKNOWN,
                provider_payment_id=lookup.provider_payment_id,
                amount_minor=None,
                currency=None,
                paid_at=None,
                raw_response={
                    "simulated": True,
                    "sale_reference": lookup.sale_reference,
                    "found": False,
                },
            )

        return ProviderPaymentStatusResult(
            found=True,
            status=NormalizedEventStatus(row.status),
            provider_payment_id=row.provider_payment_id,
            amount_minor=(
                row.paid_amount_minor
                if row.paid_amount_minor is not None
                else row.amount_minor
            ),
            currency=row.paid_currency or row.currency,
            paid_at=row.paid_at,
            raw_response={
                "simulated": True,
                "flow": "raast_p2m_mimic",
                "session_token": row.session_token,
                "provider_qr_id": row.provider_qr_id,
                "qr_payload": row.qr_payload,
                "expires_at": row.expires_at.astimezone(timezone.utc).isoformat(),
                "branch_code": row.branch_code,
                "sale_reference": row.sale_reference,
                "status": row.status,
            },
        )
