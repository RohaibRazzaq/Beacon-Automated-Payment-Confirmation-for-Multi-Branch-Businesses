"""Day 4 unit and PostgreSQL integration tests for head-office dashboard and access boundaries."""

from datetime import date, datetime, timedelta, timezone
import json
import re
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.mock.adapter import sign_mock_webhook
from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.core.time import utc_now
from app.db.models.branch import Branch
from app.db.models.merchant import Merchant, ProviderMode
from app.db.models.sale import Sale, SaleStatus
from app.db.models.user import User, UserRole
from app.services.dashboard_service import (
    DashboardFilterError,
    parse_dashboard_filters,
)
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


def _send_paid_webhook(
    client: TestClient,
    *,
    sale_reference: str,
    amount_minor: int,
    event_id: str,
    payment_id: str,
    currency: str = "PKR",
) -> None:
    secret = get_settings().mock_webhook_secret
    body = json.dumps(
        {
            "event_id": event_id,
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": payment_id,
            "sale_reference": sale_reference,
            "amount_minor": amount_minor,
            "currency": currency,
        }
    ).encode("utf-8")
    headers = sign_mock_webhook(body, secret=secret, event_id=event_id)
    resp = client.post("/webhooks/mock", content=body, headers=headers)
    assert resp.status_code == 200


@pytest.mark.unit
def test_dashboard_filter_parsing_validation_unit() -> None:
    empty = parse_dashboard_filters(
        branch_id=" ", cashier_id="", date_str=None, status="  "
    )
    assert empty.branch_id is None
    assert empty.cashier_id is None
    assert empty.date_pkt is None
    assert empty.status is None
    assert empty.has_any() is False

    bid = uuid.uuid4()
    cid = uuid.uuid4()
    valid = parse_dashboard_filters(
        branch_id=str(bid),
        cashier_id=str(cid),
        date_str="2026-11-29",
        status="PAID",
    )
    assert valid.branch_id == bid
    assert valid.cashier_id == cid
    assert valid.date_pkt == date(2026, 11, 29)
    assert valid.status == "paid"
    assert valid.has_any() is True

    for kwargs in (
        {"branch_id": "not-a-uuid"},
        {"cashier_id": "12345"},
        {"date_str": "2026-13-40"},
        {"date_str": "29-11-2026"},
        {"status": "refunded"},
    ):
        with pytest.raises(DashboardFilterError):
            parse_dashboard_filters(**kwargs)


@pytest.mark.integration
def test_head_office_dashboard_filtered_totals_and_simultaneous_equal_amount_branches(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    merchant = db_session.scalars(
        select(Merchant).where(Merchant.slug == "al-khan-bakery")
    ).one()
    br_01 = db_session.scalars(select(Branch).where(Branch.code == "BR-01")).one()
    br_02 = db_session.scalars(select(Branch).where(Branch.code == "BR-02")).one()
    cashier_gulberg = db_session.scalars(
        select(User).where(User.username == "cashier_gulberg")
    ).one()
    cashier_dha = db_session.scalars(
        select(User).where(User.username == "cashier_dha")
    ).one()

    # Add a 3rd branch to confirm unlimited branches show cleanly in dashboard breakdown
    _login_client(client, "admin")
    admin_html = client.get("/admin").text
    csrf_admin = _extract_csrf(admin_html)
    assert (
        client.post(
            "/admin/branches",
            data={
                "code": "BR-03",
                "name": "Model Town Branch",
                "city": "Lahore",
                "csrf_token": csrf_admin,
            },
            follow_redirects=False,
        ).status_code
        == 303
    )

    # Gulberg creates 3 sales: PKR 2,000 (paid), PKR 1,500 (paid), PKR 3,000 (wrong amount -> review_required)
    client.cookies.clear()
    _login_client(client, "cashier_gulberg")
    g_eq = client.post(
        "/api/sales", json={"amount_minor": 200000, "idempotency_key": "d4-g1"}
    ).json()
    g_2 = client.post(
        "/api/sales", json={"amount_minor": 150000, "idempotency_key": "d4-g2"}
    ).json()
    g_rev = client.post(
        "/api/sales", json={"amount_minor": 300000, "idempotency_key": "d4-g3"}
    ).json()

    # DHA creates 2 sales: equal PKR 2,000 (stays pending), PKR 500 (expires)
    client.cookies.clear()
    _login_client(client, "cashier_dha")
    d_eq = client.post(
        "/api/sales", json={"amount_minor": 200000, "idempotency_key": "d4-d1"}
    ).json()
    d_exp = client.post(
        "/api/sales", json={"amount_minor": 50000, "idempotency_key": "d4-d2"}
    ).json()

    # Mark d_exp expired in DB and trigger webhooks for g_eq, g_2, g_rev
    exp_sale = db_session.get(Sale, uuid.UUID(d_exp["id"]))
    assert exp_sale is not None
    exp_sale.expires_at = utc_now() - timedelta(minutes=1)
    db_session.commit()

    _send_paid_webhook(
        client,
        sale_reference=g_eq["reference"],
        amount_minor=200000,
        event_id="EVT-D4-G1",
        payment_id="PAY-D4-G1",
    )
    _send_paid_webhook(
        client,
        sale_reference=g_2["reference"],
        amount_minor=150000,
        event_id="EVT-D4-G2",
        payment_id="PAY-D4-G2",
    )
    _send_paid_webhook(
        client,
        sale_reference=g_rev["reference"],
        amount_minor=100000,
        event_id="EVT-D4-G3",
        payment_id="PAY-D4-G3",
    )

    # Admin checks unfiltered dashboard
    client.cookies.clear()
    _login_client(client, "admin")
    unfiltered = client.get("/dashboard/summary").json()
    assert unfiltered["summary"]["total_count"] == 5
    assert unfiltered["summary"]["paid_count"] == 2
    assert unfiltered["summary"]["paid_total_minor"] == 350000
    assert unfiltered["summary"]["paid_total_formatted"] == "PKR 3,500.00"
    assert unfiltered["summary"]["pending_count"] == 1
    assert unfiltered["summary"]["expired_count"] == 1
    assert unfiltered["summary"]["review_required_count"] == 1
    assert len(unfiltered["by_branch"]) == 3

    admin_page = client.get("/admin")
    assert admin_page.status_code == 200
    assert "PKR 3,500.00" in admin_page.text
    assert g_eq["reference"] in admin_page.text
    assert d_eq["reference"] in admin_page.text
    assert "Model Town Branch" in admin_page.text

    # Filter by BR-01
    br1_sum = client.get(f"/dashboard/summary?branch_id={br_01.id}").json()
    assert br1_sum["summary"]["total_count"] == 3
    assert br1_sum["summary"]["paid_count"] == 2
    assert br1_sum["summary"]["paid_total_minor"] == 350000
    assert br1_sum["summary"]["pending_count"] == 0
    assert br1_sum["summary"]["review_required_count"] == 1
    assert len(br1_sum["by_branch"]) == 1
    assert br1_sum["by_branch"][0]["branch_code"] == "BR-01"

    # Filter by BR-02
    br2_sum = client.get(f"/dashboard/summary?branch_id={br_02.id}").json()
    assert br2_sum["summary"]["total_count"] == 2
    assert br2_sum["summary"]["paid_count"] == 0
    assert br2_sum["summary"]["paid_total_minor"] == 0
    assert br2_sum["summary"]["pending_count"] == 1
    assert br2_sum["summary"]["expired_count"] == 1

    # Filter by cashier_dha
    cashier_tx = client.get(
        f"/dashboard/transactions?cashier_id={cashier_dha.id}"
    ).json()
    assert cashier_tx["count"] == 2
    assert all(tx["cashier_id"] == str(cashier_dha.id) for tx in cashier_tx["transactions"])

    # Filter by status=paid vs status=expired
    paid_only = client.get("/dashboard/summary?status=paid").json()
    assert paid_only["summary"]["total_count"] == 2
    assert paid_only["summary"]["paid_total_minor"] == 350000
    exp_only = client.get("/dashboard/summary?status=expired").json()
    assert exp_only["summary"]["total_count"] == 1
    assert exp_only["summary"]["paid_total_minor"] == 0
    assert exp_only["summary"]["expired_count"] == 1

    # HTML /admin with filter shows Active Filters banner & filtered total
    html_br2 = client.get(f"/admin?branch_id={br_02.id}&status=pending")
    assert html_br2.status_code == 200
    assert "Active Filters Applied" in html_br2.text
    assert d_eq["reference"] in html_br2.text
    assert g_eq["reference"] not in html_br2.text


@pytest.mark.integration
def test_dashboard_pkt_date_boundary_filter_across_utc_midnight(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")

    s_nov28 = client.post(
        "/api/sales", json={"amount_minor": 100000, "idempotency_key": "pkt-28"}
    ).json()
    s_nov29 = client.post(
        "/api/sales", json={"amount_minor": 250000, "idempotency_key": "pkt-29"}
    ).json()

    _send_paid_webhook(
        client,
        sale_reference=s_nov28["reference"],
        amount_minor=100000,
        event_id="EVT-PKT-28",
        payment_id="PAY-PKT-28",
    )
    _send_paid_webhook(
        client,
        sale_reference=s_nov29["reference"],
        amount_minor=250000,
        event_id="EVT-PKT-29",
        payment_id="PAY-PKT-29",
    )

    # Both created on UTC 2026-11-28, but 18:30Z is 23:30 PKT (Nov 28) while 20:00Z is 01:00 PKT (Nov 29)
    db_28 = db_session.get(Sale, uuid.UUID(s_nov28["id"]))
    db_29 = db_session.get(Sale, uuid.UUID(s_nov29["id"]))
    assert db_28 is not None and db_29 is not None
    db_28.created_at = datetime(2026, 11, 28, 18, 30, tzinfo=timezone.utc)
    db_29.created_at = datetime(2026, 11, 28, 20, 0, tzinfo=timezone.utc)
    db_session.commit()

    client.cookies.clear()
    _login_client(client, "admin")

    sum_28 = client.get("/dashboard/summary?date=2026-11-28").json()
    assert sum_28["summary"]["paid_count"] == 1
    assert sum_28["summary"]["paid_total_minor"] == 100000

    sum_29 = client.get("/dashboard/summary?date=2026-11-29").json()
    assert sum_29["summary"]["paid_count"] == 1
    assert sum_29["summary"]["paid_total_minor"] == 250000

    tx_29 = client.get("/dashboard/transactions?date=2026-11-29").json()
    assert tx_29["count"] == 1
    assert tx_29["transactions"][0]["reference"] == s_nov29["reference"]


@pytest.mark.integration
def test_dashboard_sweeps_expired_sales_automatically_before_counting(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")
    sale = client.post(
        "/api/sales", json={"amount_minor": 100000, "idempotency_key": "sweep-1"}
    ).json()

    db_sale = db_session.get(Sale, uuid.UUID(sale["id"]))
    assert db_sale is not None
    db_sale.expires_at = utc_now() - timedelta(minutes=5)
    db_session.commit()

    client.cookies.clear()
    _login_client(client, "admin")
    summary = client.get("/dashboard/summary").json()["summary"]
    assert summary["pending_count"] == 0
    assert summary["expired_count"] == 1


@pytest.mark.integration
def test_server_side_access_boundaries_across_roles_branches_and_merchants(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))

    # Create a second isolated merchant with its own branch, cashier, admin, and paid sale
    other_merchant = Merchant(
        name="Karachi Sweets",
        slug="karachi-sweets",
        provider_key="mock",
        provider_mode=ProviderMode.SIMULATED.value,
        provider_merchant_ref="DEMO-KHI-001",
    )
    db_session.add(other_merchant)
    db_session.flush()
    other_branch = Branch(
        merchant_id=other_merchant.id,
        code="KHI-01",
        name="Saddar Branch",
        city="Karachi",
    )
    db_session.add(other_branch)
    db_session.flush()
    other_cashier = User(
        merchant_id=other_merchant.id,
        branch_id=other_branch.id,
        username="cashier_khi",
        full_name="Sana Tariq",
        role=UserRole.CASHIER.value,
        password_hash=hash_password(DEMO_DEFAULT_PASSWORD),
    )
    other_admin = User(
        merchant_id=other_merchant.id,
        branch_id=None,
        username="admin_khi",
        full_name="Karachi Admin",
        role=UserRole.ADMIN.value,
        password_hash=hash_password(DEMO_DEFAULT_PASSWORD),
    )
    db_session.add(other_cashier)
    db_session.add(other_admin)
    db_session.commit()

    # Karachi cashier creates and receives PKR 9,999.00 sale
    _login_client(client, "cashier_khi")
    khi_sale = client.post(
        "/api/sales", json={"amount_minor": 999900, "idempotency_key": "khi-s1"}
    ).json()
    _send_paid_webhook(
        client,
        sale_reference=khi_sale["reference"],
        amount_minor=999900,
        event_id="EVT-KHI-1",
        payment_id="PAY-KHI-1",
    )

    # Unauthenticated checks
    client.cookies.clear()
    assert client.get("/dashboard/summary").status_code == 401
    assert client.get("/dashboard/transactions").status_code == 401
    assert client.get("/admin", follow_redirects=False).status_code == 303
    assert (
        client.post(
            f"/admin/sales/{khi_sale['id']}/reconcile",
            data={"csrf_token": "x"},
            follow_redirects=False,
        ).status_code
        == 303
    )

    # Cashier cannot access head-office HTML or JSON dashboard APIs
    _login_client(client, "cashier_gulberg")
    assert client.get("/admin").status_code == 403
    assert client.get("/dashboard/summary").status_code == 403
    assert client.get("/dashboard/transactions").status_code == 403
    assert (
        client.post(
            f"/admin/sales/{khi_sale['id']}/reconcile",
            data={"csrf_token": "x"},
        ).status_code
        == 403
    )

    # Admin cannot create sales via cashier routes
    client.cookies.clear()
    _login_client(client, "admin")
    assert (
        client.post(
            "/api/sales", json={"amount_minor": 100000, "idempotency_key": "adm-no"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/cashier/sales",
            data={"amount_pkr": "1000", "idempotency_key": "adm-no", "csrf_token": "x"},
        ).status_code
        == 403
    )

    # Al Khan Bakery admin sees ZERO Karachi Sweets data
    summary_alkhan = client.get("/dashboard/summary").json()
    assert summary_alkhan["summary"]["total_count"] == 0
    assert summary_alkhan["summary"]["paid_total_minor"] == 0
    assert client.get("/dashboard/transactions").json()["count"] == 0

    # Cross-merchant branch_id / cashier_id filter tampering -> 403
    assert client.get(f"/dashboard/summary?branch_id={other_branch.id}").status_code == 403
    assert (
        client.get(f"/dashboard/transactions?cashier_id={other_cashier.id}").status_code
        == 403
    )
    assert client.get(f"/admin?branch_id={other_branch.id}").status_code == 403

    # Cross-merchant reconcile from /admin -> 403
    admin_csrf = _extract_csrf(client.get("/admin").text)
    assert (
        client.post(
            f"/admin/sales/{khi_sale['id']}/reconcile",
            data={"csrf_token": admin_csrf},
        ).status_code
        == 403
    )

    # Malformed filter values -> 400
    assert client.get("/dashboard/summary?date=bad-date").status_code == 400
    assert client.get("/dashboard/transactions?status=bogus").status_code == 400
    assert client.get("/admin?date=2026-99-99").status_code == 400


@pytest.mark.integration
def test_admin_dashboard_on_demand_reconcile_recovers_dropped_webhook(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")
    sale = client.post(
        "/api/sales", json={"amount_minor": 200000, "idempotency_key": "adm-rec-1"}
    ).json()

    sim_csrf = _extract_csrf(client.get(f"/simulator?ref={sale['reference']}").text)
    assert (
        client.post(
            "/simulator/trigger",
            data={
                "csrf_token": sim_csrf,
                "sale_reference": sale["reference"],
                "action": "paid_silent",
                "custom_payment_id": "MOCKPAY-ADM-REC-1",
            },
        ).status_code
        == 200
    )

    client.cookies.clear()
    _login_client(client, "admin")
    before_html = client.get("/admin").text
    admin_csrf = _extract_csrf(before_html)
    assert "PKR 0.00" in before_html

    # Invalid CSRF rejected
    assert (
        client.post(
            f"/admin/sales/{sale['id']}/reconcile",
            data={"csrf_token": "wrong-csrf"},
        ).status_code
        == 403
    )

    # Valid CSRF recovers paid confirmation and updates KPI totals immediately
    after = client.post(
        f"/admin/sales/{sale['id']}/reconcile",
        data={"csrf_token": admin_csrf},
    )
    assert after.status_code == 200
    assert "recovered_paid" in after.text
    assert "PKR 2,000.00" in after.text
    assert "MOCKPAY-ADM-REC-1" in after.text
