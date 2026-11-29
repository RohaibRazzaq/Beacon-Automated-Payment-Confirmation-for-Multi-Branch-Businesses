"""Day 3 unit and PostgreSQL integration tests for provider ledger, status lookup, and PayFast skeleton."""

from datetime import timedelta
import json
import re
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.base import (
    PaymentStatusLookup,
    ProviderNotConfiguredError,
    QRCreateOutcome,
    QRCreateRequest,
)
from app.adapters.mock.adapter import (
    MockProviderAdapter,
    record_simulated_provider_outcome,
    sign_mock_webhook,
)
from app.adapters.payfast_pk.adapter import PayFastPakistanAdapter
from app.adapters.registry import get_provider_adapter
from app.core.config import Settings, get_settings
from app.core.time import utc_now
from app.db.models.branch import Branch
from app.db.models.merchant import Merchant, ProviderMode
from app.db.models.mock_provider import MockProviderTransaction
from app.db.models.sale import Sale, SaleStatus
from scripts.seed_demo import DEMO_DEFAULT_PASSWORD, seed_demo_data


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match is not None, "Missing csrf_token hidden field."
    return match.group(1)


def _login_client(
    client: TestClient, username: str, password: str = DEMO_DEFAULT_PASSWORD
) -> None:
    resp = client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )
    assert resp.status_code == 303


@pytest.mark.unit
def test_payfast_pk_adapter_rejects_south_africa_url_and_unverified_calls() -> None:
    sa_settings = Settings(
        _env_file=None,
        payfast_pk_base_url="https://sandbox.payfast.co.za/eng/process",
        payfast_pk_merchant_id="10059358",
        payfast_pk_secured_key="fcvjv69ksj4gq",
        payfast_pk_webhook_secret="secret",
    )
    sa_adapter = PayFastPakistanAdapter(sa_settings)
    issues = sa_adapter.validate_configuration()
    assert any("payfast.co.za" in item.lower() for item in issues)

    with pytest.raises(ProviderNotConfiguredError, match=r"payfast\.co\.za"):
        get_provider_adapter("payfast_pk", sa_settings)

    pk_settings = Settings(
        _env_file=None,
        payfast_pk_base_url="https://sandbox.gopayfast.example.invalid",
        payfast_pk_merchant_id="PK-M-1",
        payfast_pk_secured_key="pk-key",
        payfast_pk_webhook_secret="pk-wh",
    )
    pk_adapter = PayFastPakistanAdapter(pk_settings)
    assert pk_adapter.validate_configuration() == []
    assert pk_adapter.provider_key == "payfast_pk"
    assert pk_adapter.provider_mode == ProviderMode.SANDBOX

    req = QRCreateRequest(
        sale_reference="BCN-BR-01-TEST",
        idempotency_key="idem-pk-1",
        amount_minor=200000,
        currency="PKR",
        merchant_ref="M-1",
        branch_code="BR-01",
        branch_name="Gulberg Branch",
        expiry_minutes=15,
    )
    with pytest.raises(ProviderNotConfiguredError, match="blocked until official Raast P2M"):
        pk_adapter.create_dynamic_qr(req)
    with pytest.raises(ProviderNotConfiguredError, match="blocked until official Raast P2M"):
        pk_adapter.verify_webhook({}, b"{}")
    with pytest.raises(ProviderNotConfiguredError, match="blocked until official Raast P2M"):
        pk_adapter.normalize_event({}, b"{}")
    with pytest.raises(ProviderNotConfiguredError, match="blocked until official Raast P2M"):
        pk_adapter.get_payment_status(PaymentStatusLookup(sale_reference="BCN-BR-01-TEST"))


@pytest.mark.unit
def test_mock_adapter_emits_simulated_session_token_without_breaking_qr_format() -> None:
    adapter = MockProviderAdapter(webhook_secret="mock-sec")
    res = adapter.create_dynamic_qr(
        QRCreateRequest(
            sale_reference="BCN-BR-01-TOK",
            idempotency_key="idem-tok-1",
            amount_minor=200000,
            currency="PKR",
            merchant_ref="DEMO-ALKHAN-001",
            branch_code="BR-01",
            branch_name="Gulberg Branch",
            expiry_minutes=15,
        )
    )
    assert res.outcome == QRCreateOutcome.CREATED
    assert (
        res.qr_payload
        == "BEACON-SIMULATED-RAAST|REF=BCN-BR-01-TOK|AMT=2000.00|CUR=PKR|BR=BR-01"
    )
    token = res.raw_response.get("simulated_session_token")
    assert isinstance(token, str) and token.startswith("SIMTOK-")


@pytest.mark.integration
def test_mock_provider_ledger_persists_qr_and_status_lookup_matches_all_six_fields(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")

    create_resp = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "ledger-match-1"},
    )
    assert create_resp.status_code == 201
    sale = create_resp.json()

    ledger_row = db_session.scalars(
        select(MockProviderTransaction).where(
            MockProviderTransaction.sale_reference == sale["reference"]
        )
    ).first()
    assert ledger_row is not None
    assert ledger_row.session_token.startswith("SIMTOK-")
    assert ledger_row.provider_qr_id == sale["provider_qr_id"]
    assert ledger_row.branch_code == "BR-01"
    assert ledger_row.status == "pending"

    sim_page = client.get(f"/simulator?ref={sale['reference']}")
    assert sim_page.status_code == 200
    assert ledger_row.session_token in sim_page.text
    csrf = _extract_csrf(sim_page.text)

    # Pay through simulator -> records ledger + delivers signed webhook
    pay_resp = client.post(
        "/simulator/trigger",
        data={
            "csrf_token": csrf,
            "sale_reference": sale["reference"],
            "action": "paid",
            "custom_payment_id": "MOCKPAY-MATCH-6FIELDS",
        },
    )
    assert pay_resp.status_code == 200

    reconcile_resp = client.post(f"/api/sales/{sale['id']}/reconcile")
    assert reconcile_resp.status_code == 200
    report = reconcile_resp.json()
    assert report["provider_found"] is True
    assert report["beacon_status"] == "paid"
    assert report["provider_status"] == "paid"
    assert report["provider_payment_id"] == "MOCKPAY-MATCH-6FIELDS"
    assert report["reconciled_action"] == "matched"
    assert report["mismatches"] == []
    assert len(report["comparisons"]) == 6
    assert all(row["matches"] is True for row in report["comparisons"])


@pytest.mark.integration
def test_dropped_webhook_recovered_via_provider_status_lookup_and_cashier_button(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")

    sale = client.post(
        "/api/sales",
        json={"amount_minor": 350000, "idempotency_key": "drop-wh-1"},
    ).json()

    sim_page = client.get(f"/simulator?ref={sale['reference']}")
    csrf_sim = _extract_csrf(sim_page.text)

    # Simulate customer paying at provider while webhook is dropped
    silent_resp = client.post(
        "/simulator/trigger",
        data={
            "csrf_token": csrf_sim,
            "sale_reference": sale["reference"],
            "action": "paid_silent",
            "custom_payment_id": "MOCKPAY-SILENT-350",
        },
    )
    assert silent_resp.status_code == 200
    assert "Webhook intentionally dropped" in silent_resp.text

    # Beacon still shows pending before reconciliation
    assert client.get(f"/api/sales/{sale['id']}").json()["status"] == "pending"

    # Cashier clicks "Check Status With Provider" on sale detail screen
    detail_html = client.get(f"/cashier/sales/{sale['id']}").text
    csrf_cashier = _extract_csrf(detail_html)

    reconcile_page = client.post(
        f"/cashier/sales/{sale['id']}/reconcile",
        data={"csrf_token": csrf_cashier},
    )
    assert reconcile_page.status_code == 200
    assert "Payment Confirmed" in reconcile_page.text
    assert "MOCKPAY-SILENT-350" in reconcile_page.text
    assert "recovered_paid" in reconcile_page.text
    assert "Beacon vs Provider Comparison" in reconcile_page.text
    assert "All Fields Match" in reconcile_page.text

    # Re-checking status again is cleanly idempotent
    second_reconcile = client.post(f"/api/sales/{sale['id']}/reconcile")
    assert second_reconcile.status_code == 200
    assert second_reconcile.json()["reconciled_action"] == "matched"
    assert second_reconcile.json()["mismatches"] == []


@pytest.mark.integration
def test_status_lookup_enforces_amount_mismatch_duplicate_payment_id_and_late_expiry(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")

    # 1. Amount mismatch recorded at provider -> reconciliation flags review_required
    s_amt = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "rec-amt-1"},
    ).json()
    record_simulated_provider_outcome(
        db_session,
        sale_reference=s_amt["reference"],
        status="paid",
        provider_payment_id="MOCKPAY-REC-AMT",
        paid_amount_minor=150000,
        paid_currency="PKR",
    )
    rep_amt = client.post(f"/api/sales/{s_amt['id']}/reconcile").json()
    assert rep_amt["reconciled_action"] == "flagged_review"
    assert rep_amt["beacon_status"] == "review_required"
    assert "amount" in rep_amt["mismatches"]
    assert "status" in rep_amt["mismatches"]

    # 2. Duplicate provider_payment_id already on sale_a cannot pay sale_b via status lookup
    s_first = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "rec-dup-a"},
    ).json()
    s_second = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "rec-dup-b"},
    ).json()
    secret = get_settings().mock_webhook_secret
    wh_body = json.dumps(
        {
            "event_id": "EVT-REC-DUP-1",
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": "MOCKPAY-REC-SHARED",
            "sale_reference": s_first["reference"],
            "amount_minor": 200000,
            "currency": "PKR",
        }
    ).encode("utf-8")
    wh_headers = sign_mock_webhook(
        wh_body, secret=secret, event_id="EVT-REC-DUP-1"
    )
    assert client.post("/webhooks/mock", content=wh_body, headers=wh_headers).status_code == 200

    record_simulated_provider_outcome(
        db_session,
        sale_reference=s_second["reference"],
        status="paid",
        provider_payment_id="MOCKPAY-REC-SHARED",
        paid_amount_minor=200000,
        paid_currency="PKR",
    )
    rep_dup = client.post(f"/api/sales/{s_second['id']}/reconcile").json()
    assert rep_dup["reconciled_action"] == "flagged_review"
    assert rep_dup["beacon_status"] == "review_required"

    # 3. Late paid status after local QR expiry -> review_required
    s_exp = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "rec-exp-1"},
    ).json()
    db_sale = db_session.get(Sale, uuid.UUID(s_exp["id"]))
    assert db_sale is not None
    db_sale.expires_at = utc_now() - timedelta(minutes=2)
    db_session.commit()

    record_simulated_provider_outcome(
        db_session,
        sale_reference=s_exp["reference"],
        status="paid",
        provider_payment_id="MOCKPAY-REC-LATE",
        paid_amount_minor=200000,
        paid_currency="PKR",
    )
    rep_late = client.post(f"/api/sales/{s_exp['id']}/reconcile").json()
    assert rep_late["reconciled_action"] == "flagged_review"
    assert rep_late["beacon_status"] == "review_required"


@pytest.mark.integration
def test_reconcile_endpoint_enforces_branch_and_merchant_permissions(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")
    gulberg_sale = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "rec-auth-1"},
    ).json()

    # Unauthenticated -> 401 on JSON API, 303 on cashier HTML route
    client.cookies.clear()
    assert client.post(f"/api/sales/{gulberg_sale['id']}/reconcile").status_code == 401
    assert (
        client.post(
            f"/cashier/sales/{gulberg_sale['id']}/reconcile",
            data={"csrf_token": "x"},
            follow_redirects=False,
        ).status_code
        == 303
    )

    # Cross-branch cashier (DHA) -> 403 on both API and cashier route
    _login_client(client, "cashier_dha")
    dha_home = client.get("/cashier")
    dha_csrf = _extract_csrf(dha_home.text)
    assert client.post(f"/api/sales/{gulberg_sale['id']}/reconcile").status_code == 403
    assert (
        client.post(
            f"/cashier/sales/{gulberg_sale['id']}/reconcile",
            data={"csrf_token": dha_csrf},
            follow_redirects=False,
        ).status_code
        == 403
    )

    # Head-office admin of the SAME merchant CAN run /api/sales/{id}/reconcile (200),
    # while HTML /cashier/sales/{id}/reconcile stays cashier-only (403)
    client.cookies.clear()
    _login_client(client, "admin")
    assert client.post(f"/api/sales/{gulberg_sale['id']}/reconcile").status_code == 200
    assert (
        client.post(
            f"/cashier/sales/{gulberg_sale['id']}/reconcile",
            data={"csrf_token": "x"},
            follow_redirects=False,
        ).status_code
        == 403
    )

    # Other merchant admin -> 403 on cross-merchant sale
    other_merchant = Merchant(
        name="Karachi Sweets",
        slug="karachi-sweets",
        provider_key="mock",
        provider_mode=ProviderMode.SIMULATED.value,
    )
    db_session.add(other_merchant)
    db_session.flush()
    other_branch = Branch(
        merchant_id=other_merchant.id, code="BR-01", name="Saddar", city="Karachi"
    )
    db_session.add(other_branch)
    db_session.flush()
    from app.core.security import hash_password
    from app.db.models.user import User, UserRole

    other_admin = User(
        merchant_id=other_merchant.id,
        branch_id=None,
        username="other_admin",
        full_name="Other Admin",
        role=UserRole.ADMIN.value,
        password_hash=hash_password(DEMO_DEFAULT_PASSWORD),
    )
    db_session.add(other_admin)
    db_session.commit()

    client.cookies.clear()
    _login_client(client, "other_admin")
    assert client.post(f"/api/sales/{gulberg_sale['id']}/reconcile").status_code == 403
