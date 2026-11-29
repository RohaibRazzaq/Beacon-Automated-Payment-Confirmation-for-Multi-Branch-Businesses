"""Day 6 unit and PostgreSQL integration tests for UI polish, demo reset safety, and rehearsals."""

import asyncio
from datetime import timedelta
import json
import re
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.qr import render_qr_svg_inline
from app.core.time import utc_now
from app.db.models.branch import Branch
from app.db.models.merchant import Merchant, ProviderMode
from app.db.models.mock_provider import MockProviderTransaction
from app.db.models.payment_event import PaymentEvent
from app.db.models.reconciliation import ReconciliationTask, ReconciliationTaskType
from app.db.models.sale import Sale
from app.db.models.user import User
from scripts.reset_demo import (
    DemoResetSafetyError,
    reset_demo_environment,
    validate_demo_reset_safety,
)
from scripts.run_day6_rehearsal import run_single_rehearsal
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
def test_qr_svg_has_high_contrast_and_quiet_zone() -> None:
    svg = render_qr_svg_inline(
        "BEACON-SIMULATED-RAAST|REF=BCN-BR-01-TEST|AMT=2000.00|CUR=PKR|BR=BR-01"
    )
    assert svg.startswith("<svg")
    assert 'transform="scale(7)"' in svg
    assert 'fill="#fff"' in svg
    assert 'stroke="#000"' in svg
    # 4-module quiet zone starts drawing modules at x=4
    assert "M4 4.5" in svg


@pytest.mark.unit
def test_demo_reset_refuses_production_staging_remote_db_and_real_provider_keys() -> None:
    local_db = "postgresql+psycopg://beacon:pass@127.0.0.1:5432/beacon"
    safe = Settings(_env_file=None, app_env="development")
    validate_demo_reset_safety(None, safe, database_url=local_db)

    # Disallowed environments
    for bad_env in ("production", "staging", "sandbox", "live", ""):
        with pytest.raises(DemoResetSafetyError, match="APP_ENV"):
            validate_demo_reset_safety(
                None,
                Settings(_env_file=None, app_env=bad_env),
                database_url=local_db,
            )

    # Disallowed remote or hostless DB URLs
    for bad_db in (
        "postgresql+psycopg://beacon:pass@prod-db.internal:5432/beacon",
        "sqlite:///./local.db",
    ):
        with pytest.raises(DemoResetSafetyError, match="host"):
            validate_demo_reset_safety(None, safe, database_url=bad_db)

    # Disallowed non-mock default provider key
    with pytest.raises(DemoResetSafetyError, match="DEFAULT_PROVIDER_KEY"):
        validate_demo_reset_safety(
            None,
            Settings(_env_file=None, app_env="development", default_provider_key="payfast_pk"),
            database_url=local_db,
        )

    # Disallowed real PayFast PK or Safepay credentials
    for override in (
        {"payfast_pk_base_url": "https://sandbox.gopayfast.example.invalid"},
        {"payfast_pk_secured_key": "real-key"},
        {"payfast_pk_webhook_secret": "real-wh"},
        {"safepay_aggregator_id": "agg-1"},
        {"safepay_aggregator_secret_key": "sec-1"},
        {"safepay_webhook_secret": "sp-wh"},
    ):
        with pytest.raises(DemoResetSafetyError, match="real provider credentials"):
            validate_demo_reset_safety(
                None,
                Settings(_env_file=None, app_env="development", **override),
                database_url=local_db,
            )


@pytest.mark.integration
def test_demo_reset_refuses_sandbox_or_live_merchant_without_deleting_data(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")
    sale = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "reset-guard-1"},
    ).json()

    merchant = db_session.scalars(select(Merchant)).one()
    test_url = get_settings().test_database_url
    safe_settings = Settings(_env_file=None, app_env="development")

    for bad_provider_key, bad_mode in (
        ("mock", ProviderMode.SANDBOX.value),
        ("payfast_pk", ProviderMode.SIMULATED.value),
        ("safepay", ProviderMode.LIVE.value),
    ):
        merchant.provider_key = bad_provider_key
        merchant.provider_mode = bad_mode
        db_session.commit()

        with pytest.raises(DemoResetSafetyError, match="non-simulated|mode=|provider="):
            reset_demo_environment(
                db_session, settings=safe_settings, database_url=test_url
            )

        # Ensure existing sale row remained completely untouched!
        assert db_session.get(Sale, uuid.UUID(sale["id"])) is not None


@pytest.mark.integration
def test_demo_reset_wipes_simulated_sales_and_reseeds_idempotently(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")
    sale = client.post(
        "/api/sales",
        json={"amount_minor": 175000, "idempotency_key": "reset-wipe-1"},
    ).json()
    db_session.add(
        ReconciliationTask(
            sale_id=uuid.UUID(sale["id"]),
            task_type=ReconciliationTaskType.POLL_STATUS.value,
        )
    )
    db_session.commit()

    assert int(db_session.scalar(select(func.count()).select_from(Sale)) or 0) == 1
    assert (
        int(
            db_session.scalar(
                select(func.count()).select_from(MockProviderTransaction)
            )
            or 0
        )
        == 1
    )

    test_url = get_settings().test_database_url
    safe_settings = Settings(_env_file=None, app_env="development")
    summary_1 = reset_demo_environment(
        db_session, settings=safe_settings, database_url=test_url
    )
    assert summary_1["sales_after_reset"] == 0
    assert summary_1["merchants"] == 1
    assert summary_1["branches"] == 2
    assert summary_1["users"] == 3
    assert summary_1["provider_mode"] == "simulated"

    for model in (Sale, PaymentEvent, ReconciliationTask, MockProviderTransaction):
        assert int(db_session.scalar(select(func.count()).select_from(model)) or 0) == 0
    assert int(db_session.scalar(select(func.count()).select_from(Merchant)) or 0) == 1
    assert int(db_session.scalar(select(func.count()).select_from(Branch)) or 0) == 2
    assert int(db_session.scalar(select(func.count()).select_from(User)) or 0) == 3

    # Safe to execute multiple times consecutively
    summary_2 = reset_demo_environment(
        db_session, settings=safe_settings, database_url=test_url
    )
    assert summary_2["sales_after_reset"] == 0


@pytest.mark.integration
def test_ui_polish_guidance_loading_attributes_and_mode_badge_across_views(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))

    # Login screen & shared loading feedback JS asset
    login_page = client.get("/login")
    assert login_page.status_code == 200
    assert "/static/js/ui_feedback.js" in login_page.text
    assert 'data-loading-text="Signing in…"' in login_page.text
    assert client.get("/static/js/ui_feedback.js").status_code == 200

    # Cashier home: amount guidance + submit loading state + SIMULATED PAYMENTS badge
    _login_client(client, "cashier_gulberg")
    cashier_home = client.get("/cashier")
    assert cashier_home.status_code == 200
    assert "SIMULATED PAYMENTS" in cashier_home.text
    assert "Enter a PKR amount with up to 2 decimal places" in cashier_home.text
    assert 'data-loading-text="Generating QR…"' in cashier_home.text

    sale = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "ui-polish-1"},
    ).json()

    # Pending detail page: quiet-zone QR + scan hint + counter guidance + loading attr
    pending_html = client.get(f"/cashier/sales/{sale['id']}").text
    assert "SIMULATED PAYMENTS" in pending_html
    assert "Customer scans with any Raast-enabled bank app" in pending_html
    assert "Counter Guidance:" in pending_html
    assert 'data-loading-text="Checking Provider…"' in pending_html
    assert "M4 4.5" in pending_html

    # Expired detail page: explicit retry guidance
    db_sale = db_session.get(Sale, uuid.UUID(sale["id"]))
    assert db_sale is not None
    db_sale.expires_at = utc_now() - timedelta(minutes=2)
    db_session.commit()
    expired_html = client.get(f"/cashier/sales/{sale['id']}").text
    assert "Retry Guidance:" in expired_html
    assert "Start Next Sale" in expired_html

    # Paid detail page (fresh sale paid via simulator)
    sale_paid = client.post(
        "/api/sales",
        json={"amount_minor": 150000, "idempotency_key": "ui-polish-2"},
    ).json()
    sim_html = client.get(f"/simulator?ref={sale_paid['reference']}").text
    assert 'name="action"' in sim_html
    sim_csrf = _extract_csrf(sim_html)
    assert (
        client.post(
            "/simulator/trigger",
            data={
                "csrf_token": sim_csrf,
                "sale_reference": sale_paid["reference"],
                "action": "paid",
            },
        ).status_code
        == 200
    )
    paid_html = client.get(f"/cashier/sales/{sale_paid['id']}").text
    assert "Next Step:" in paid_html
    assert "Hand over the order" in paid_html

    # Admin dashboard: loading states on sweep, per-row check, and branch creation
    client.cookies.clear()
    _login_client(client, "admin")
    admin_html = client.get("/admin").text
    assert "SIMULATED PAYMENTS" in admin_html
    assert 'data-loading-text="Running Sweep…"' in admin_html
    assert 'data-loading-text="Checking…"' in admin_html
    assert 'data-loading-text="Creating Branch…"' in admin_html


@pytest.mark.integration
def test_two_consecutive_demo_rehearsals_succeed_from_clean_reset(
    db_engine: Engine, db_session: Session
) -> None:
    test_url = get_settings().test_database_url
    SessionLocalFactory = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        class_=Session,
    )
    # Seed initial state so validator has a simulated merchant row cleanly
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    db_session.close()

    for rehearsal_idx in (1, 2):
        res = asyncio.run(
            run_single_rehearsal(
                SessionLocalFactory,
                database_url=test_url,
                rehearsal_number=rehearsal_idx,
            )
        )
        assert res["rehearsal"] == rehearsal_idx
        assert res["grand_paid_formatted"] == "PKR 4,000.00"
        assert res["br01_filtered_formatted"] == "PKR 2,000.00"
        assert res["mode"] == "simulated"
