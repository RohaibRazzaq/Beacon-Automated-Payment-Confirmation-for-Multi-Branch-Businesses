"""Non-database unit tests covering core helpers, models, adapter, and lifecycle."""

from datetime import date, datetime, timedelta, timezone
import json
import warnings

import pytest
from sqlalchemy.exc import SAWarning
from sqlalchemy.orm import configure_mappers

from app.adapters.base import (
    NormalizedEventStatus,
    NormalizedPaymentEvent,
    PaymentStatusLookup,
    ProviderNotConfiguredError,
    QRCreateOutcome,
    QRCreateRequest,
    QRCreateResult,
)
from app.adapters.mock.adapter import (
    MOCK_HEADER_EVENT_ID,
    MOCK_HEADER_SIGNATURE,
    MOCK_HEADER_TIMESTAMP,
    MockProviderAdapter,
    sign_mock_webhook,
)
from app.adapters.registry import get_provider_adapter
from app.core.config import Settings
from app.core.security import (
    generate_csrf_token,
    hash_password,
    hash_session_token,
    verify_csrf_token,
    verify_password,
)
from app.core.time import format_pkt, format_pkr_minor, pkt_date_bounds_utc, utc_now
import app.db.models  # noqa: F401
from app.db.models.merchant import ProviderMode
from app.db.models.sale import SaleStatus
from app.services.sale_lifecycle import (
    SaleTransitionError,
    apply_creation_result,
    can_transition,
    evaluate_payment_event,
    require_transition,
)

pytestmark = pytest.mark.unit


def test_sqlalchemy_mappers_configure_without_warnings() -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", SAWarning)
        configure_mappers()
    sa_warnings = [w for w in caught if issubclass(w.category, SAWarning)]
    assert sa_warnings == []


def test_config_payfast_pk_placeholders_default_unconfigured() -> None:
    unconfigured = Settings(
        _env_file=None,
        payfast_pk_base_url="",
        payfast_pk_merchant_id="",
        payfast_pk_secured_key="",
    )
    assert unconfigured.payfast_pk_configured() is False

    partial = Settings(
        _env_file=None,
        payfast_pk_base_url="https://sandbox.example.invalid",
        payfast_pk_merchant_id="M123",
        payfast_pk_secured_key="   ",
    )
    assert partial.payfast_pk_configured() is False

    configured = Settings(
        _env_file=None,
        payfast_pk_base_url="https://sandbox.example.invalid",
        payfast_pk_merchant_id="M123",
        payfast_pk_secured_key="sec-key",
    )
    assert configured.payfast_pk_configured() is True


def test_password_hashing_and_malformed_inputs() -> None:
    h1 = hash_password("BeaconDemo123!")
    h2 = hash_password("BeaconDemo123!")
    assert h1 != h2
    assert h1.startswith("scrypt$")
    assert verify_password("BeaconDemo123!", h1) is True
    assert verify_password("WrongPassword", h1) is False
    assert verify_password("", h1) is False
    assert verify_password("BeaconDemo123!", "") is False
    assert verify_password("BeaconDemo123!", "not-a-valid-hash") is False
    assert verify_password("BeaconDemo123!", "scrypt$bad$8$1$aa$bb") is False

    with pytest.raises(ValueError):
        hash_password("")


def test_csrf_token_generation_and_verification() -> None:
    token_hash = hash_session_token("raw-session-token-abc")
    other_hash = hash_session_token("raw-session-token-xyz")
    secret = "test-secret"
    csrf = generate_csrf_token(token_hash, secret)

    assert verify_csrf_token(token_hash, secret, csrf) is True
    assert verify_csrf_token(token_hash, secret, "tampered") is False
    assert verify_csrf_token(token_hash, secret, None) is False
    assert verify_csrf_token(token_hash, secret, "") is False
    assert verify_csrf_token(other_hash, secret, csrf) is False


def test_pkt_timezone_midnight_rollover_and_pkr_formatting() -> None:
    # 2026-11-29 01:00 PKT (+05:00) == 2026-11-28 20:00 UTC
    early_morning_pkt_in_utc = datetime(2026, 11, 28, 20, 0, tzinfo=timezone.utc)
    start_nov29, end_nov29 = pkt_date_bounds_utc(date(2026, 11, 29))
    start_nov28, end_nov28 = pkt_date_bounds_utc(date(2026, 11, 28))

    assert start_nov29 <= early_morning_pkt_in_utc < end_nov29
    assert not (start_nov28 <= early_morning_pkt_in_utc < end_nov28)

    # 2026-11-28 23:59:59 PKT == 2026-11-28 18:59:59 UTC
    late_night_nov28_utc = datetime(2026, 11, 28, 18, 59, 59, tzinfo=timezone.utc)
    assert start_nov28 <= late_night_nov28_utc < end_nov28
    assert not (start_nov29 <= late_night_nov28_utc < end_nov29)

    assert format_pkt(None) == "—"
    assert "PKT" in format_pkt(early_morning_pkt_in_utc)
    assert "29 Nov 2026, 01:00 AM PKT" == format_pkt(early_morning_pkt_in_utc)

    assert format_pkr_minor(200000) == "PKR 2,000.00"
    assert format_pkr_minor(200050) == "PKR 2,000.50"
    assert format_pkr_minor(5) == "PKR 0.05"


def test_mock_adapter_create_dynamic_qr_valid_and_invalid() -> None:
    adapter = MockProviderAdapter(webhook_secret="mock-secret")
    assert adapter.provider_key == "mock"
    assert adapter.provider_mode == ProviderMode.SIMULATED

    res = adapter.create_dynamic_qr(
        QRCreateRequest(
            sale_reference="BCN-BR01-0001",
            idempotency_key="idem-1",
            amount_minor=200000,
            currency="PKR",
            merchant_ref="DEMO-ALKHAN-001",
            branch_code="BR-01",
            branch_name="Gulberg Branch",
            expiry_minutes=15,
        )
    )
    assert res.outcome == QRCreateOutcome.CREATED
    assert res.provider_qr_id is not None and res.provider_qr_id.startswith("MOCKQR-")
    assert res.qr_payload == "BEACON-SIMULATED-RAAST|REF=BCN-BR01-0001|AMT=2000.00|CUR=PKR|BR=BR-01"
    assert res.raw_response["simulated"] is True
    assert res.expires_at is not None and res.expires_at > utc_now()

    bad_currency = adapter.create_dynamic_qr(
        QRCreateRequest(
            sale_reference="BCN-BR01-0002",
            idempotency_key="idem-2",
            amount_minor=200000,
            currency="ZAR",
            merchant_ref="DEMO-ALKHAN-001",
            branch_code="BR-01",
            branch_name="Gulberg Branch",
            expiry_minutes=15,
        )
    )
    assert bad_currency.outcome == QRCreateOutcome.REJECTED

    bad_amount = adapter.create_dynamic_qr(
        QRCreateRequest(
            sale_reference="BCN-BR01-0003",
            idempotency_key="idem-3",
            amount_minor=0,
            currency="PKR",
            merchant_ref="DEMO-ALKHAN-001",
            branch_code="BR-01",
            branch_name="Gulberg Branch",
            expiry_minutes=15,
        )
    )
    assert bad_amount.outcome == QRCreateOutcome.REJECTED


def test_mock_adapter_webhook_verification_and_tamper_resistance() -> None:
    secret = "beacon-mock-secret"
    adapter = MockProviderAdapter(webhook_secret=secret)
    body = json.dumps(
        {
            "event_id": "evt-001",
            "event_type": "payment.paid",
            "status": "paid",
            "sale_reference": "BCN-BR01-0001",
            "provider_payment_id": "MOCKPAY-991",
            "amount_minor": 200000,
            "currency": "PKR",
        }
    ).encode("utf-8")

    headers = sign_mock_webhook(body, secret=secret, event_id="evt-001")
    ok = adapter.verify_webhook(headers, body)
    assert ok.valid is True
    assert ok.event_id == "evt-001"

    # Case-insensitive headers work
    lower_headers = {k.lower(): v for k, v in headers.items()}
    assert adapter.verify_webhook(lower_headers, body).valid is True

    # Tampered body fails
    tampered_body = body.replace(b"200000", b"200")
    assert adapter.verify_webhook(headers, tampered_body).valid is False

    # Wrong secret fails
    wrong_headers = sign_mock_webhook(body, secret="wrong-secret", event_id="evt-001")
    assert adapter.verify_webhook(wrong_headers, body).valid is False

    # Missing headers fail
    no_sig = dict(headers)
    del no_sig[MOCK_HEADER_SIGNATURE]
    assert adapter.verify_webhook(no_sig, body).valid is False

    no_evt = dict(headers)
    del no_evt[MOCK_HEADER_EVENT_ID]
    assert adapter.verify_webhook(no_evt, body).valid is False

    no_ts = dict(headers)
    del no_ts[MOCK_HEADER_TIMESTAMP]
    assert adapter.verify_webhook(no_ts, body).valid is False

    # Stale timestamp (> 300s) fails
    old_ts = str(int((utc_now() - timedelta(seconds=305)).timestamp()))
    stale_headers = sign_mock_webhook(
        body, secret=secret, event_id="evt-001", timestamp=old_ts
    )
    assert adapter.verify_webhook(stale_headers, body).valid is False


def test_mock_adapter_normalize_event_and_status_stub() -> None:
    adapter = MockProviderAdapter(webhook_secret="mock-secret")
    raw_body = json.dumps(
        {
            "event_id": "evt-paid-1",
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": "MOCKPAY-100",
            "sale_reference": "BCN-BR01-100",
            "amount_minor": 150000,
            "currency": "pkr",
            "occurred_at": "2026-11-29T10:00:00Z",
        }
    ).encode("utf-8")
    normalized = adapter.normalize_event(
        {MOCK_HEADER_EVENT_ID: "evt-paid-1"}, raw_body
    )
    assert normalized.provider_key == "mock"
    assert normalized.provider_event_id == "evt-paid-1"
    assert normalized.provider_payment_id == "MOCKPAY-100"
    assert normalized.sale_reference == "BCN-BR01-100"
    assert normalized.status == NormalizedEventStatus.PAID
    assert normalized.amount_minor == 150000
    assert normalized.currency == "PKR"
    assert normalized.occurred_at is not None

    status_res = adapter.get_payment_status(
        PaymentStatusLookup(sale_reference="BCN-BR01-100")
    )
    assert status_res.found is False
    assert status_res.status == NormalizedEventStatus.UNKNOWN
    assert status_res.raw_response["simulated"] is True


def test_provider_registry_blocks_unconfigured_real_providers() -> None:
    settings = Settings(_env_file=None, mock_webhook_secret="sec")
    assert isinstance(get_provider_adapter("mock", settings), MockProviderAdapter)

    for key in ("payfast_pk", "safepay", "unknown_gw"):
        with pytest.raises(ProviderNotConfiguredError):
            get_provider_adapter(key, settings)


def test_sale_lifecycle_creation_transitions() -> None:
    created_res = QRCreateResult(
        outcome=QRCreateOutcome.CREATED,
        provider_qr_id="MOCKQR-1",
        qr_payload="BEACON-SIMULATED-RAAST|REF=R1",
        expires_at=utc_now() + timedelta(minutes=15),
        raw_response={},
    )
    d1 = apply_creation_result(SaleStatus.CREATING, created_res)
    assert d1.next_status == SaleStatus.PENDING and d1.should_update is True

    rejected_res = QRCreateResult(
        outcome=QRCreateOutcome.REJECTED,
        provider_qr_id=None,
        qr_payload=None,
        expires_at=None,
        raw_response={},
        error_message="Rejected",
    )
    d2 = apply_creation_result(SaleStatus.CREATING, rejected_res)
    assert d2.next_status == SaleStatus.CREATION_FAILED

    ambiguous_res = QRCreateResult(
        outcome=QRCreateOutcome.AMBIGUOUS,
        provider_qr_id=None,
        qr_payload=None,
        expires_at=None,
        raw_response={},
        error_message="Timeout",
    )
    d3 = apply_creation_result(SaleStatus.CREATING, ambiguous_res)
    assert d3.next_status == SaleStatus.REVIEW_REQUIRED

    with pytest.raises(SaleTransitionError):
        apply_creation_result(SaleStatus.PENDING, created_res)


def _event(
    *,
    status: NormalizedEventStatus,
    payment_id: str | None = "MOCKPAY-1",
    amount_minor: int | None = 200000,
    currency: str | None = "PKR",
) -> NormalizedPaymentEvent:
    return NormalizedPaymentEvent(
        provider_key="mock",
        provider_event_id="evt-1",
        provider_payment_id=payment_id,
        sale_reference="BCN-1",
        event_type=f"payment.{status.value}",
        status=status,
        amount_minor=amount_minor,
        currency=currency,
        occurred_at=utc_now(),
        raw_payload={},
    )


def test_sale_lifecycle_payment_invariants_and_adversarial_edges() -> None:
    # PENDING -> PAID on valid confirmation
    ok = evaluate_payment_event(
        SaleStatus.PENDING,
        200000,
        "PKR",
        None,
        _event(status=NormalizedEventStatus.PAID, payment_id="PAY-1"),
    )
    assert ok.next_status == SaleStatus.PAID and ok.should_update is True

    # PAID + duplicate PAID with same provider_payment_id -> idempotent no-op
    dup = evaluate_payment_event(
        SaleStatus.PAID,
        200000,
        "PKR",
        "PAY-1",
        _event(status=NormalizedEventStatus.PAID, payment_id="PAY-1"),
    )
    assert dup.next_status == SaleStatus.PAID
    assert dup.should_update is False
    assert dup.is_idempotent_noop is True

    # PAID + conflicting different provider_payment_id -> raises SaleTransitionError
    with pytest.raises(SaleTransitionError):
        evaluate_payment_event(
            SaleStatus.PAID,
            200000,
            "PKR",
            "PAY-1",
            _event(status=NormalizedEventStatus.PAID, payment_id="PAY-OTHER"),
        )

    # PAID + PENDING/FAILED/EXPIRED -> ignored (never overwrites PAID)
    for st in (
        NormalizedEventStatus.PENDING,
        NormalizedEventStatus.FAILED,
        NormalizedEventStatus.EXPIRED,
    ):
        ignored = evaluate_payment_event(
            SaleStatus.PAID, 200000, "PKR", "PAY-1", _event(status=st)
        )
        assert ignored.next_status == SaleStatus.PAID
        assert ignored.should_update is False
        assert ignored.is_idempotent_noop is True

    # Amount mismatch -> REVIEW_REQUIRED
    amt_mismatch = evaluate_payment_event(
        SaleStatus.PENDING,
        200000,
        "PKR",
        None,
        _event(status=NormalizedEventStatus.PAID, amount_minor=150000),
    )
    assert amt_mismatch.next_status == SaleStatus.REVIEW_REQUIRED

    # Currency mismatch (e.g. ZAR) -> REVIEW_REQUIRED
    cur_mismatch = evaluate_payment_event(
        SaleStatus.PENDING,
        200000,
        "PKR",
        None,
        _event(status=NormalizedEventStatus.PAID, currency="ZAR"),
    )
    assert cur_mismatch.next_status == SaleStatus.REVIEW_REQUIRED

    # Missing provider_payment_id -> REVIEW_REQUIRED
    no_pid = evaluate_payment_event(
        SaleStatus.PENDING,
        200000,
        "PKR",
        None,
        _event(status=NormalizedEventStatus.PAID, payment_id=None),
    )
    assert no_pid.next_status == SaleStatus.REVIEW_REQUIRED

    # Late PAID after local QR expiry -> REVIEW_REQUIRED
    late_paid = evaluate_payment_event(
        SaleStatus.EXPIRED,
        200000,
        "PKR",
        None,
        _event(status=NormalizedEventStatus.PAID, payment_id="PAY-LATE"),
    )
    assert late_paid.next_status == SaleStatus.REVIEW_REQUIRED
    assert late_paid.should_update is True

    # PENDING -> EXPIRED
    exp = evaluate_payment_event(
        SaleStatus.PENDING,
        200000,
        "PKR",
        None,
        _event(status=NormalizedEventStatus.EXPIRED, payment_id=None),
    )
    assert exp.next_status == SaleStatus.EXPIRED and exp.should_update is True

    # Terminal transition guards
    assert can_transition(SaleStatus.PAID, SaleStatus.PENDING) is False
    assert can_transition(SaleStatus.CREATION_FAILED, SaleStatus.PENDING) is False
    with pytest.raises(SaleTransitionError):
        require_transition(SaleStatus.PAID, SaleStatus.EXPIRED)
