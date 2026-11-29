"""Recorded 24-transaction multi-branch verification runner for Day 5 against beacon_test."""

from datetime import timedelta
import json
import os
from pathlib import Path
import sys
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.adapters.mock.adapter import (
    MockProviderAdapter,
    record_simulated_provider_outcome,
    sign_mock_webhook,
)
from app.core.config import Settings, get_settings
from app.core.time import format_pkr_minor, utc_now
from app.db.models.payment_event import PaymentEvent
from app.db.models.reconciliation import ReconciliationTaskType
from app.db.models.sale import Sale, SaleStatus
from app.db.session import get_db
from app.main import create_app
from app.services.reconciliation_worker import (
    enqueue_reconciliation_task,
    run_merchant_reconciliation_sweep,
)
from scripts.seed_demo import DEMO_DEFAULT_PASSWORD, seed_demo_data


def _resolve_test_db_url() -> str:
    raw = os.environ.get("TEST_DATABASE_URL") or get_settings().test_database_url
    parsed = make_url(raw)
    if not parsed.database or not parsed.database.endswith("_test"):
        raise RuntimeError(
            f"Refusing to run verification against non-test DB: {parsed.database!r}"
        )
    return raw


def _sign_and_post_webhook(
    client: TestClient,
    secret: str,
    *,
    event_id: str,
    event_type: str,
    status: str,
    sale_reference: str,
    provider_payment_id: str | None,
    amount_minor: int,
    currency: str = "PKR",
) -> dict[str, object]:
    body = json.dumps(
        {
            "event_id": event_id,
            "event_type": event_type,
            "status": status,
            "sale_reference": sale_reference,
            "provider_payment_id": provider_payment_id,
            "amount_minor": amount_minor,
            "currency": currency,
        }
    ).encode("utf-8")
    headers = sign_mock_webhook(body, secret=secret, event_id=event_id)
    resp = client.post("/webhooks/mock", content=body, headers=headers)
    assert resp.status_code == 200, f"Unexpected status {resp.status_code}: {resp.text}"
    return resp.json()


def _create_sale(
    client: TestClient, amount_minor: int, idem_key: str
) -> dict[str, object]:
    resp = client.post(
        "/api/sales",
        json={"amount_minor": amount_minor, "idempotency_key": idem_key},
    )
    assert resp.status_code in (200, 201), f"Sale creation failed: {resp.text}"
    return resp.json()


def main() -> int:
    test_url = _resolve_test_db_url()
    alembic_url = (
        make_url(test_url)
        .update_query_dict({"connect_timeout": "3"})
        .render_as_string(hide_password=False)
    )
    prev_db = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = alembic_url
    try:
        command.upgrade(Config(str(ROOT_DIR / "alembic.ini")), "head")
    finally:
        if prev_db is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_db

    engine = create_engine(
        test_url,
        pool_pre_ping=True,
        future=True,
        connect_args={
            "connect_timeout": 3,
            "options": "-c lock_timeout=5000 -c statement_timeout=10000",
        },
    )
    TestSessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        class_=Session,
    )

    app = create_app()

    def override_get_db():
        with TestSessionLocal() as sess:
            yield sess

    app.dependency_overrides[get_db] = override_get_db
    settings = get_settings()
    secret = settings.mock_webhook_secret

    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE mock_provider_transactions, reconciliation_tasks, "
                "payment_events, sales, user_sessions, users, branches, merchants "
                "RESTART IDENTITY CASCADE"
            )
        )

    with TestSessionLocal() as db:
        seed_demo_data(db, Settings(_env_file=None, app_env="development"))

    recorded_rows: list[dict[str, object]] = []
    expected_br01_paid = 0
    expected_br02_paid = 0

    with (
        TestClient(app) as gulberg,
        TestClient(app) as dha,
        TestClient(app) as admin_client,
    ):
        assert (
            gulberg.post(
                "/login",
                data={"username": "cashier_gulberg", "password": DEMO_DEFAULT_PASSWORD},
                follow_redirects=False,
            ).status_code
            == 303
        )
        assert (
            dha.post(
                "/login",
                data={"username": "cashier_dha", "password": DEMO_DEFAULT_PASSWORD},
                follow_redirects=False,
            ).status_code
            == 303
        )
        assert (
            admin_client.post(
                "/login",
                data={"username": "admin", "password": DEMO_DEFAULT_PASSWORD},
                follow_redirects=False,
            ).status_code
            == 303
        )

        # Group A: 8 normal paid transactions across BR-01 & BR-02 (incl. equal PKR 2,000.00)
        normal_specs = [
            ("TX-01", "BR-01", gulberg, 200000, "Normal Paid (Equal Amt A)"),
            ("TX-02", "BR-02", dha, 200000, "Normal Paid (Equal Amt B)"),
            ("TX-03", "BR-01", gulberg, 125050, "Normal Paid"),
            ("TX-04", "BR-02", dha, 180000, "Normal Paid"),
            ("TX-05", "BR-01", gulberg, 350000, "Normal Paid"),
            ("TX-06", "BR-02", dha, 420075, "Normal Paid"),
            ("TX-07", "BR-01", gulberg, 95000, "Normal Paid"),
            ("TX-08", "BR-02", dha, 60025, "Normal Paid"),
        ]
        for idx, (label, branch_code, cli, amt, desc) in enumerate(normal_specs, start=1):
            sale = _create_sale(cli, amt, f"d5-{label.lower()}")
            with TestSessionLocal() as db:
                record_simulated_provider_outcome(
                    db,
                    sale_reference=str(sale["reference"]),
                    status="paid",
                    provider_payment_id=f"MOCKPAY-D5-{idx:02d}",
                )
            _sign_and_post_webhook(
                admin_client,
                secret,
                event_id=f"EVT-D5-{idx:02d}",
                event_type="payment.paid",
                status="paid",
                sale_reference=str(sale["reference"]),
                provider_payment_id=f"MOCKPAY-D5-{idx:02d}",
                amount_minor=amt,
            )
            latest = cli.get(f"/api/sales/{sale['id']}").json()
            assert latest["status"] == "paid"
            if branch_code == "BR-01":
                expected_br01_paid += amt
            else:
                expected_br02_paid += amt
            recorded_rows.append(
                {
                    "tx": label,
                    "branch": branch_code,
                    "scenario": desc,
                    "amount": format_pkr_minor(amt),
                    "reference": sale["reference"],
                    "final_status": latest["status"],
                }
            )

        # Group B: Duplicate webhook deliveries (TX-09 identical event_id, TX-10 distinct event_id same payment_id)
        tx09 = _create_sale(gulberg, 150000, "d5-tx-09")
        with TestSessionLocal() as db:
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx09["reference"]),
                status="paid",
                provider_payment_id="MOCKPAY-D5-09",
            )
        r9a = _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-09",
            event_type="payment.paid",
            status="paid",
            sale_reference=str(tx09["reference"]),
            provider_payment_id="MOCKPAY-D5-09",
            amount_minor=150000,
        )
        r9b = _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-09",
            event_type="payment.paid",
            status="paid",
            sale_reference=str(tx09["reference"]),
            provider_payment_id="MOCKPAY-D5-09",
            amount_minor=150000,
        )
        assert r9a["outcome"] == "processed" and r9b["outcome"] == "duplicate_ignored"
        expected_br01_paid += 150000
        recorded_rows.append(
            {
                "tx": "TX-09",
                "branch": "BR-01",
                "scenario": "Duplicate Event ID Replay",
                "amount": format_pkr_minor(150000),
                "reference": tx09["reference"],
                "final_status": "paid",
            }
        )

        tx10 = _create_sale(dha, 275000, "d5-tx-10")
        with TestSessionLocal() as db:
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx10["reference"]),
                status="paid",
                provider_payment_id="MOCKPAY-D5-10",
            )
        r10a = _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-10-A",
            event_type="payment.paid",
            status="paid",
            sale_reference=str(tx10["reference"]),
            provider_payment_id="MOCKPAY-D5-10",
            amount_minor=275000,
        )
        r10b = _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-10-B",
            event_type="payment.paid",
            status="paid",
            sale_reference=str(tx10["reference"]),
            provider_payment_id="MOCKPAY-D5-10",
            amount_minor=275000,
        )
        assert r10a["outcome"] == "processed" and r10b["outcome"] == "ignored_duplicate"
        expected_br02_paid += 275000
        recorded_rows.append(
            {
                "tx": "TX-10",
                "branch": "BR-02",
                "scenario": "Duplicate Payment ID Same Sale",
                "amount": format_pkr_minor(275000),
                "reference": tx10["reference"],
                "final_status": "paid",
            }
        )

        # Group C: Out-of-order delayed events after PAID
        tx11 = _create_sale(gulberg, 210000, "d5-tx-11")
        with TestSessionLocal() as db:
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx11["reference"]),
                status="paid",
                provider_payment_id="MOCKPAY-D5-11",
            )
        _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-11-PAID",
            event_type="payment.paid",
            status="paid",
            sale_reference=str(tx11["reference"]),
            provider_payment_id="MOCKPAY-D5-11",
            amount_minor=210000,
        )
        for suffix, ev_type, st in (
            ("PEND", "payment.pending", "pending"),
            ("FAIL", "payment.failed", "failed"),
            ("EXP", "payment.expired", "expired"),
        ):
            r_late = _sign_and_post_webhook(
                admin_client,
                secret,
                event_id=f"EVT-D5-11-{suffix}",
                event_type=ev_type,
                status=st,
                sale_reference=str(tx11["reference"]),
                provider_payment_id=None,
                amount_minor=210000,
            )
            assert r_late["outcome"] == "ignored_duplicate"
        expected_br01_paid += 210000
        recorded_rows.append(
            {
                "tx": "TX-11",
                "branch": "BR-01",
                "scenario": "Out-of-Order Pending/Failed/Expired",
                "amount": format_pkr_minor(210000),
                "reference": tx11["reference"],
                "final_status": gulberg.get(f"/api/sales/{tx11['id']}").json()["status"],
            }
        )

        tx12 = _create_sale(dha, 190000, "d5-tx-12")
        with TestSessionLocal() as db:
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx12["reference"]),
                status="paid",
                provider_payment_id="MOCKPAY-D5-12",
            )
        _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-12-PAID",
            event_type="payment.paid",
            status="paid",
            sale_reference=str(tx12["reference"]),
            provider_payment_id="MOCKPAY-D5-12",
            amount_minor=190000,
        )
        r12_conflict = _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-12-CONFLICT",
            event_type="payment.paid",
            status="paid",
            sale_reference=str(tx12["reference"]),
            provider_payment_id="MOCKPAY-D5-12-OTHER",
            amount_minor=190000,
        )
        assert r12_conflict["outcome"] == "flagged_review"
        assert dha.get(f"/api/sales/{tx12['id']}").json()["status"] == "paid"
        expected_br02_paid += 190000
        recorded_rows.append(
            {
                "tx": "TX-12",
                "branch": "BR-02",
                "scenario": "Out-of-Order Conflicting Payment ID",
                "amount": format_pkr_minor(190000),
                "reference": tx12["reference"],
                "final_status": "paid",
            }
        )

        # Group D: Dropped webhooks recovered via sweep worker
        tx13 = _create_sale(gulberg, 310000, "d5-tx-13")
        tx14 = _create_sale(dha, 245000, "d5-tx-14")
        with TestSessionLocal() as db:
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx13["reference"]),
                status="paid",
                provider_payment_id="MOCKPAY-D5-13-SILENT",
            )
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx14["reference"]),
                status="paid",
                provider_payment_id="MOCKPAY-D5-14-SILENT",
            )

        # Group E: Local expiry cases
        tx15 = _create_sale(gulberg, 80000, "d5-tx-15")
        with TestSessionLocal() as db:
            s15 = db.get(Sale, uuid.UUID(str(tx15["id"])))
            assert s15 is not None
            s15.expires_at = utc_now() - timedelta(minutes=5)
            db.commit()
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx15["reference"]),
                status="expired",
            )
        assert gulberg.get(f"/api/sales/{tx15['id']}").json()["status"] == "expired"
        recorded_rows.append(
            {
                "tx": "TX-15",
                "branch": "BR-01",
                "scenario": "Local & Provider Expiry",
                "amount": format_pkr_minor(80000),
                "reference": tx15["reference"],
                "final_status": "expired",
            }
        )

        tx16 = _create_sale(dha, 110000, "d5-tx-16")
        with TestSessionLocal() as db:
            s16 = db.get(Sale, uuid.UUID(str(tx16["id"])))
            assert s16 is not None
            s16.expires_at = utc_now() - timedelta(minutes=5)
            db.commit()
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx16["reference"]),
                status="paid",
                provider_payment_id="MOCKPAY-D5-16-LATE",
            )
        r16 = _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-16-LATE",
            event_type="payment.paid",
            status="paid",
            sale_reference=str(tx16["reference"]),
            provider_payment_id="MOCKPAY-D5-16-LATE",
            amount_minor=110000,
        )
        assert r16["sale_status"] == "review_required"
        recorded_rows.append(
            {
                "tx": "TX-16",
                "branch": "BR-02",
                "scenario": "Late Paid After Local Expiry",
                "amount": format_pkr_minor(110000),
                "reference": tx16["reference"],
                "final_status": "review_required",
            }
        )

        # Group F: Amount and Currency mismatches
        tx17 = _create_sale(gulberg, 200000, "d5-tx-17")
        with TestSessionLocal() as db:
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx17["reference"]),
                status="paid",
                provider_payment_id="MOCKPAY-D5-17-AMT",
                paid_amount_minor=150000,
                paid_currency="PKR",
            )
        r17 = _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-17",
            event_type="payment.paid",
            status="paid",
            sale_reference=str(tx17["reference"]),
            provider_payment_id="MOCKPAY-D5-17-AMT",
            amount_minor=150000,
            currency="PKR",
        )
        assert r17["sale_status"] == "review_required"
        recorded_rows.append(
            {
                "tx": "TX-17",
                "branch": "BR-01",
                "scenario": "Amount Mismatch (1500 vs 2000)",
                "amount": format_pkr_minor(200000),
                "reference": tx17["reference"],
                "final_status": "review_required",
            }
        )

        tx18 = _create_sale(dha, 220000, "d5-tx-18")
        with TestSessionLocal() as db:
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx18["reference"]),
                status="paid",
                provider_payment_id="MOCKPAY-D5-18-ZAR",
                paid_amount_minor=220000,
                paid_currency="ZAR",
            )
        r18 = _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-18",
            event_type="payment.paid",
            status="paid",
            sale_reference=str(tx18["reference"]),
            provider_payment_id="MOCKPAY-D5-18-ZAR",
            amount_minor=220000,
            currency="ZAR",
        )
        assert r18["sale_status"] == "review_required"
        recorded_rows.append(
            {
                "tx": "TX-18",
                "branch": "BR-02",
                "scenario": "Currency Mismatch (ZAR vs PKR)",
                "amount": format_pkr_minor(220000),
                "reference": tx18["reference"],
                "final_status": "review_required",
            }
        )

        # Group G: Cross-sale duplicate provider_payment_id replay
        tx19 = _create_sale(gulberg, 140000, "d5-tx-19")
        tx20 = _create_sale(dha, 140000, "d5-tx-20")
        with TestSessionLocal() as db:
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx19["reference"]),
                status="paid",
                provider_payment_id="MOCKPAY-D5-REPLAY",
            )
        r19 = _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-19",
            event_type="payment.paid",
            status="paid",
            sale_reference=str(tx19["reference"]),
            provider_payment_id="MOCKPAY-D5-REPLAY",
            amount_minor=140000,
        )
        r20 = _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-20",
            event_type="payment.paid",
            status="paid",
            sale_reference=str(tx20["reference"]),
            provider_payment_id="MOCKPAY-D5-REPLAY",
            amount_minor=140000,
        )
        assert r19["sale_status"] == "paid"
        assert r20["sale_status"] == "review_required"
        expected_br01_paid += 140000
        recorded_rows.append(
            {
                "tx": "TX-19",
                "branch": "BR-01",
                "scenario": "Original Payment Before Replay",
                "amount": format_pkr_minor(140000),
                "reference": tx19["reference"],
                "final_status": "paid",
            }
        )
        recorded_rows.append(
            {
                "tx": "TX-20",
                "branch": "BR-02",
                "scenario": "Cross-Sale Duplicate Payment ID Blocked",
                "amount": format_pkr_minor(140000),
                "reference": tx20["reference"],
                "final_status": "review_required",
            }
        )

        # Group H: Ambiguous QR creation recovery (TX-21 created before timeout; TX-22 absent before timeout)
        orig_create_qr = MockProviderAdapter.create_dynamic_qr

        def timeout_after_write(self, request):
            orig_create_qr(self, request)
            raise TimeoutError("Simulated provider timeout after QR persisted.")

        MockProviderAdapter.create_dynamic_qr = timeout_after_write  # type: ignore[method-assign]
        try:
            tx21 = _create_sale(gulberg, 170000, "d5-tx-21")
        finally:
            MockProviderAdapter.create_dynamic_qr = orig_create_qr  # type: ignore[method-assign]
        assert tx21["status"] == "review_required" and tx21["provider_qr_id"] is None

        def timeout_before_write(self, request):
            raise TimeoutError("Simulated provider timeout before request landed.")

        MockProviderAdapter.create_dynamic_qr = timeout_before_write  # type: ignore[method-assign]
        try:
            tx22 = _create_sale(dha, 230000, "d5-tx-22")
        finally:
            MockProviderAdapter.create_dynamic_qr = orig_create_qr  # type: ignore[method-assign]
        assert tx22["status"] == "review_required" and tx22["provider_qr_id"] is None

        # Group I: Provider disagreements (TX-23 pending vs failed; TX-24 paid vs failed)
        tx23 = _create_sale(gulberg, 90000, "d5-tx-23")
        with TestSessionLocal() as db:
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx23["reference"]),
                status="failed",
            )

        tx24 = _create_sale(dha, 165000, "d5-tx-24")
        with TestSessionLocal() as db:
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx24["reference"]),
                status="paid",
                provider_payment_id="MOCKPAY-D5-24",
            )
        _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-24",
            event_type="payment.paid",
            status="paid",
            sale_reference=str(tx24["reference"]),
            provider_payment_id="MOCKPAY-D5-24",
            amount_minor=165000,
        )
        with TestSessionLocal() as db:
            record_simulated_provider_outcome(
                db,
                sale_reference=str(tx24["reference"]),
                status="failed",
            )
            enqueue_reconciliation_task(
                db,
                sale_id=uuid.UUID(str(tx24["id"])),
                task_type=ReconciliationTaskType.POLL_STATUS,
            )

        # Execute bounded reconciliation sweep via admin JSON API
        sweep_resp = admin_client.post("/dashboard/reconcile-outstanding")
        assert sweep_resp.status_code == 200, sweep_resp.text
        sweep_data = sweep_resp.json()["sweep"]
        assert sweep_data["recovered_paid"] == 2  # TX-13, TX-14
        assert sweep_data["recovered_creation"] == 2  # TX-21, TX-22
        assert sweep_data["mismatches_count"] >= 2

        expected_br01_paid += 310000  # TX-13 recovered
        expected_br02_paid += 245000  # TX-14 recovered
        recorded_rows.append(
            {
                "tx": "TX-13",
                "branch": "BR-01",
                "scenario": "Dropped Webhook Recovered by Worker",
                "amount": format_pkr_minor(310000),
                "reference": tx13["reference"],
                "final_status": gulberg.get(f"/api/sales/{tx13['id']}").json()["status"],
            }
        )
        recorded_rows.append(
            {
                "tx": "TX-14",
                "branch": "BR-02",
                "scenario": "Dropped Webhook Recovered by Worker",
                "amount": format_pkr_minor(245000),
                "reference": tx14["reference"],
                "final_status": dha.get(f"/api/sales/{tx14['id']}").json()["status"],
            }
        )

        # Complete payments for TX-21 & TX-22 now that their QRs were recovered to pending
        for label, branch_code, cli, tx_obj, amt, pid in (
            ("TX-21", "BR-01", gulberg, tx21, 170000, "MOCKPAY-D5-21"),
            ("TX-22", "BR-02", dha, tx22, 230000, "MOCKPAY-D5-22"),
        ):
            assert cli.get(f"/api/sales/{tx_obj['id']}").json()["status"] == "pending"
            with TestSessionLocal() as db:
                record_simulated_provider_outcome(
                    db,
                    sale_reference=str(tx_obj["reference"]),
                    status="paid",
                    provider_payment_id=pid,
                )
            _sign_and_post_webhook(
                admin_client,
                secret,
                event_id=f"EVT-D5-{label}",
                event_type="payment.paid",
                status="paid",
                sale_reference=str(tx_obj["reference"]),
                provider_payment_id=pid,
                amount_minor=amt,
            )
            latest_ambig = cli.get(f"/api/sales/{tx_obj['id']}").json()
            assert latest_ambig["status"] == "paid"
            if branch_code == "BR-01":
                expected_br01_paid += amt
            else:
                expected_br02_paid += amt
            recorded_rows.append(
                {
                    "tx": label,
                    "branch": branch_code,
                    "scenario": "Ambiguous Creation Recovered + Paid",
                    "amount": format_pkr_minor(amt),
                    "reference": tx_obj["reference"],
                    "final_status": latest_ambig["status"],
                }
            )

        # Check TX-23 & TX-24 statuses after sweep
        latest_23 = gulberg.get(f"/api/sales/{tx23['id']}").json()
        latest_24 = dha.get(f"/api/sales/{tx24['id']}").json()
        assert latest_23["status"] == "pending"
        assert latest_24["status"] == "paid"
        expected_br02_paid += 165000
        recorded_rows.append(
            {
                "tx": "TX-23",
                "branch": "BR-01",
                "scenario": "Pending vs Provider Failed Disagreement",
                "amount": format_pkr_minor(90000),
                "reference": tx23["reference"],
                "final_status": latest_23["status"],
            }
        )
        recorded_rows.append(
            {
                "tx": "TX-24",
                "branch": "BR-02",
                "scenario": "Paid Protected Against Provider Failed Disagreement",
                "amount": format_pkr_minor(165000),
                "reference": tx24["reference"],
                "final_status": latest_24["status"],
            }
        )

        # Security / auth / access probes
        bad_sig = admin_client.post(
            "/webhooks/mock",
            content=b'{"event_id":"BAD-SIG"}',
            headers={
                "X-Beacon-Mock-Event-Id": "BAD-SIG",
                "X-Beacon-Mock-Timestamp": str(int(utc_now().timestamp())),
                "X-Beacon-Mock-Signature": "sha256=deadbeef",
            },
        )
        assert bad_sig.status_code == 401
        unknown_ref = _sign_and_post_webhook(
            admin_client,
            secret,
            event_id="EVT-D5-UNKNOWN",
            event_type="payment.paid",
            status="paid",
            sale_reference="BCN-UNKNOWN-9999",
            provider_payment_id="MOCKPAY-UNK",
            amount_minor=100000,
        )
        assert unknown_ref["outcome"] == "unmatched"
        assert gulberg.get(f"/api/sales/{tx10['id']}").status_code == 403
        assert gulberg.post("/dashboard/reconcile-outstanding").status_code == 403

        # Final dashboard verification
        summary_resp = admin_client.get("/dashboard/summary").json()
        by_branch = {row["branch_code"]: row for row in summary_resp["by_branch"]}
        total_summary = summary_resp["summary"]

        assert len(recorded_rows) == 24
        assert total_summary["total_count"] == 24
        assert total_summary["paid_count"] == 18
        assert total_summary["pending_count"] == 1
        assert total_summary["expired_count"] == 1
        assert total_summary["review_required_count"] == 4
        assert total_summary["paid_total_minor"] == expected_br01_paid + expected_br02_paid
        assert by_branch["BR-01"]["paid_total_minor"] == expected_br01_paid
        assert by_branch["BR-02"]["paid_total_minor"] == expected_br02_paid

        with TestSessionLocal() as db:
            disagree_count = db.scalar(
                select(func.count())
                .select_from(PaymentEvent)
                .where(PaymentEvent.event_type == "status_lookup.disagreement")
            )
            assert int(disagree_count or 0) >= 2

    recorded_rows.sort(key=lambda item: int(str(item["tx"]).split("-")[1]))
    print("=== BEACON DAY 5 VERIFICATION SUMMARY (SIMULATED PAYMENTS MODE) ===")
    print(f"Transactions executed: {len(recorded_rows)} (12 BR-01, 12 BR-02)")
    print(f"BR-01 Paid Total: {format_pkr_minor(expected_br01_paid)} (exact minor={expected_br01_paid})")
    print(f"BR-02 Paid Total: {format_pkr_minor(expected_br02_paid)} (exact minor={expected_br02_paid})")
    print(
        f"Grand Paid Total: {format_pkr_minor(expected_br01_paid + expected_br02_paid)} "
        f"(balance drift = PKR 0.00)"
    )
    print(
        f"Sweep Disagreements Logged: {len(sweep_data['disagreements'])} -> "
        + ", ".join(
            f"{d['sale_reference']} ({','.join(d['mismatches'])})"
            for d in sweep_data["disagreements"]
        )
    )
    print("\n| TX | Branch | Scenario | Amount | Reference | Final Status |")
    print("| --- | --- | --- | --- | --- | --- |")
    for row in recorded_rows:
        print(
            f"| {row['tx']} | {row['branch']} | {row['scenario']} | "
            f"{row['amount']} | `{row['reference']}` | `{row['final_status']}` |"
        )

    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
