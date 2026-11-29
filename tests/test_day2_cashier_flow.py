"""Day 2 unit and PostgreSQL integration tests for simulated cashier flow."""

import asyncio
from collections.abc import Generator
import contextlib
from datetime import timedelta
import json
import re
import socket
import uuid

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
import uvicorn

from app.adapters.mock.adapter import MOCK_HEADER_SIGNATURE, sign_mock_webhook
from app.core.config import Settings, get_settings
from app.core.time import utc_now
from app.db.models.merchant import Merchant, ProviderMode
from app.db.models.payment_event import EventProcessingStatus, PaymentEvent
from app.db.models.sale import Sale, SaleStatus
from app.db.session import get_db
from app.main import create_app
from app.services.event_stream import SaleEventBroker
from app.services.sale_service import SaleValidationError, parse_pkr_to_minor
from scripts.seed_demo import DEMO_DEFAULT_PASSWORD, seed_demo_data


def _extract_hidden(html: str, field_name: str) -> str:
    match = re.search(
        rf'name="{re.escape(field_name)}"\s+value="([^"]+)"', html
    )
    assert match is not None, f"Missing hidden field {field_name!r}."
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
def test_pkr_amount_parsing_boundaries_and_invalid_inputs() -> None:
    assert parse_pkr_to_minor("2000") == 200000
    assert parse_pkr_to_minor(" 2,000.50 ") == 200050
    assert parse_pkr_to_minor("0.01") == 1
    assert parse_pkr_to_minor("10000000.00") == 1_000_000_000

    for bad in (
        "",
        "   ",
        "abc",
        "NaN",
        "Infinity",
        "-100",
        "0",
        "0.00",
        "10.123",
        "10000000.01",
    ):
        with pytest.raises(SaleValidationError):
            parse_pkr_to_minor(bad)


@pytest.mark.integration
def test_event_broker_publishes_only_to_matching_sale_subscribers() -> None:
    async def _run() -> None:
        broker = SaleEventBroker()
        sale_a = uuid.uuid4()
        sale_b = uuid.uuid4()

        handle_a = broker.subscribe(sale_a)
        handle_b = broker.subscribe(sale_b)

        broker.publish(sale_a, {"id": str(sale_a), "status": "paid"})
        await asyncio.sleep(0.02)

        assert not handle_a[1].empty()
        msg_a = handle_a[1].get_nowait()
        assert msg_a["status"] == "paid"
        assert handle_b[1].empty()

        broker.unsubscribe(sale_a, handle_a)
        broker.publish(sale_a, {"id": str(sale_a), "status": "ignored"})
        await asyncio.sleep(0.02)
        assert handle_a[1].empty()
        broker.unsubscribe(sale_b, handle_b)

    asyncio.run(_run())


@pytest.mark.integration
def test_cashier_sale_creation_idempotency_and_amount_conflict(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")

    home = client.get("/cashier")
    assert home.status_code == 200
    csrf = _extract_hidden(home.text, "csrf_token")
    idem_key = _extract_hidden(home.text, "idempotency_key")

    # Bad amount rejected cleanly
    bad = client.post(
        "/cashier/sales",
        data={"amount_pkr": "0", "idempotency_key": idem_key, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert bad.status_code == 400
    assert "greater than PKR 0.00" in bad.text

    # Bad CSRF rejected cleanly
    bad_csrf = client.post(
        "/cashier/sales",
        data={"amount_pkr": "2000", "idempotency_key": idem_key, "csrf_token": "bad"},
        follow_redirects=False,
    )
    assert bad_csrf.status_code == 403

    # Valid sale creation redirects to QR detail page
    created = client.post(
        "/cashier/sales",
        data={
            "amount_pkr": "2,000.00",
            "idempotency_key": idem_key,
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    location = created.headers["location"]
    assert location.startswith("/cashier/sales/")
    sale_id = location.rsplit("/", 1)[-1]

    detail = client.get(location)
    assert detail.status_code == 200
    assert "PKR 2,000.00" in detail.text
    assert "Waiting for Payment" in detail.text
    assert "SIMULATED QR" in detail.text
    assert "<svg" in detail.text

    # Reusing same idempotency_key + same amount via JSON API replays existing sale (200)
    replay = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": idem_key},
    )
    assert replay.status_code == 200
    assert replay.json()["id"] == sale_id

    # Reusing same idempotency_key with DIFFERENT amount returns 409 conflict
    conflict = client.post(
        "/api/sales",
        json={"amount_minor": 150000, "idempotency_key": idem_key},
    )
    assert conflict.status_code == 409


@pytest.mark.integration
def test_branch_isolation_simultaneous_equal_amount_sales_and_stream_auth(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))

    # Branch 1 creates PKR 2,000.00
    _login_client(client, "cashier_gulberg")
    g_resp = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "gulberg-eq-1"},
    )
    assert g_resp.status_code == 201
    gulberg_sale = g_resp.json()

    # Branch 2 creates PKR 2,000.00 simultaneously
    client.cookies.clear()
    _login_client(client, "cashier_dha")
    d_resp = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "dha-eq-1"},
    )
    assert d_resp.status_code == 201
    dha_sale = d_resp.json()

    assert gulberg_sale["id"] != dha_sale["id"]
    assert gulberg_sale["reference"] != dha_sale["reference"]
    assert gulberg_sale["branch_code"] == "BR-01"
    assert dha_sale["branch_code"] == "BR-02"

    # Branch 2 cashier cannot view/API/stream Branch 1's sale
    assert client.get(f"/cashier/sales/{gulberg_sale['id']}").status_code == 403
    assert client.get(f"/api/sales/{gulberg_sale['id']}").status_code == 403
    assert client.get(f"/cashier/sales/{gulberg_sale['id']}/stream").status_code == 403

    # Branch 2 cashier home lists DHA sale ONLY, never Gulberg sale
    dha_home = client.get("/cashier")
    assert dha_sale["reference"] in dha_home.text
    assert gulberg_sale["reference"] not in dha_home.text

    # Signed payment webhook for Gulberg sale marks ONLY Gulberg Paid
    settings = get_settings()
    body = json.dumps(
        {
            "event_id": "EVT-GULBERG-EQ-1",
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": "MOCKPAY-GULBERG-EQ-1",
            "sale_reference": gulberg_sale["reference"],
            "amount_minor": 200000,
            "currency": "PKR",
        }
    ).encode("utf-8")
    headers = sign_mock_webhook(
        body, secret=settings.mock_webhook_secret, event_id="EVT-GULBERG-EQ-1"
    )
    wh = client.post("/webhooks/mock", content=body, headers=headers)
    assert wh.status_code == 200
    assert wh.json()["sale_status"] == "paid"

    # DHA stays pending
    assert client.get(f"/api/sales/{dha_sale['id']}").json()["status"] == "pending"

    # Gulberg sees Paid
    client.cookies.clear()
    _login_client(client, "cashier_gulberg")
    g_after = client.get(f"/api/sales/{gulberg_sale['id']}").json()
    assert g_after["status"] == "paid"
    assert g_after["provider_payment_id"] == "MOCKPAY-GULBERG-EQ-1"


@pytest.mark.integration
def test_webhook_signature_rejection_persists_audit_and_leaves_sale_pending(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")
    sale = client.post(
        "/api/sales",
        json={"amount_minor": 100000, "idempotency_key": "sig-test-1"},
    ).json()

    body = json.dumps(
        {
            "event_id": "EVT-FORGED",
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": "MOCKPAY-FORGED",
            "sale_reference": sale["reference"],
            "amount_minor": 100000,
            "currency": "PKR",
        }
    ).encode("utf-8")

    # Tampered signature
    bad_headers = sign_mock_webhook(body, secret="wrong-secret", event_id="EVT-FORGED")
    resp1 = client.post("/webhooks/mock", content=body, headers=bad_headers)
    assert resp1.status_code == 401

    # Stale timestamp (> 300s)
    old_ts = str(int((utc_now() - timedelta(seconds=310)).timestamp()))
    stale_headers = sign_mock_webhook(
        body,
        secret=get_settings().mock_webhook_secret,
        event_id="EVT-STALE",
        timestamp=old_ts,
    )
    resp2 = client.post("/webhooks/mock", content=body, headers=stale_headers)
    assert resp2.status_code == 401

    rejected_count = db_session.scalar(
        select(func.count())
        .select_from(PaymentEvent)
        .where(
            PaymentEvent.signature_valid.is_(False),
            PaymentEvent.processing_status == EventProcessingStatus.REJECTED_SIGNATURE.value,
        )
    )
    assert rejected_count == 2
    assert client.get(f"/api/sales/{sale['id']}").json()["status"] == "pending"


@pytest.mark.integration
def test_webhook_idempotent_duplicate_event_and_post_paid_immutability(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")
    sale1 = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "imm-1"},
    ).json()
    sale2 = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "imm-2"},
    ).json()

    secret = get_settings().mock_webhook_secret

    def _send(payload: dict[str, object]) -> httpx.Response:
        raw = json.dumps(payload).encode("utf-8")
        hdrs = sign_mock_webhook(raw, secret=secret, event_id=str(payload["event_id"]))
        return client.post("/webhooks/mock", content=raw, headers=hdrs)

    # 1. Initial PAID
    r1 = _send(
        {
            "event_id": "EVT-IMM-1",
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": "PAY-IMM-UNIQUE",
            "sale_reference": sale1["reference"],
            "amount_minor": 200000,
            "currency": "PKR",
        }
    )
    assert r1.status_code == 200
    assert r1.json()["outcome"] == "processed"
    assert r1.json()["sale_status"] == "paid"

    # 2. Exact duplicate event_id -> duplicate_ignored
    r2 = _send(
        {
            "event_id": "EVT-IMM-1",
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": "PAY-IMM-UNIQUE",
            "sale_reference": sale1["reference"],
            "amount_minor": 200000,
            "currency": "PKR",
        }
    )
    assert r2.status_code == 200
    assert r2.json()["outcome"] == "duplicate_ignored"

    # 3. Late pending/failed cannot overwrite Paid
    for idx, st in enumerate(("pending", "failed"), start=1):
        r_late = _send(
            {
                "event_id": f"EVT-IMM-LATE-{idx}",
                "event_type": f"payment.{st}",
                "status": st,
                "sale_reference": sale1["reference"],
                "amount_minor": 200000,
                "currency": "PKR",
            }
        )
        assert r_late.status_code == 200
        assert r_late.json()["outcome"] == "ignored_duplicate"
        assert r_late.json()["sale_status"] == "paid"

    # 4. Conflicting second provider_payment_id on Paid sale flagged for review
    r_conflict = _send(
        {
            "event_id": "EVT-IMM-CONFLICT",
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": "PAY-OTHER-999",
            "sale_reference": sale1["reference"],
            "amount_minor": 200000,
            "currency": "PKR",
        }
    )
    assert r_conflict.status_code == 200
    assert r_conflict.json()["outcome"] == "flagged_review"
    assert client.get(f"/api/sales/{sale1['id']}").json()["provider_payment_id"] == "PAY-IMM-UNIQUE"

    # 5. Same provider_payment_id cannot pay a SECOND sale
    r_reuse = _send(
        {
            "event_id": "EVT-IMM-REUSE",
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": "PAY-IMM-UNIQUE",
            "sale_reference": sale2["reference"],
            "amount_minor": 200000,
            "currency": "PKR",
        }
    )
    assert r_reuse.status_code == 200
    assert r_reuse.json()["outcome"] == "flagged_review"
    assert r_reuse.json()["sale_status"] == "review_required"
    assert client.get(f"/api/sales/{sale2['id']}").json()["status"] == "review_required"


@pytest.mark.integration
def test_webhook_amount_currency_mismatch_unknown_ref_and_late_paid_after_expiry(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")
    secret = get_settings().mock_webhook_secret

    def _send(payload: dict[str, object]) -> dict[str, object]:
        raw = json.dumps(payload).encode("utf-8")
        hdrs = sign_mock_webhook(raw, secret=secret, event_id=str(payload["event_id"]))
        resp = client.post("/webhooks/mock", content=raw, headers=hdrs)
        assert resp.status_code == 200
        return resp.json()

    # Unknown reference
    unk = _send(
        {
            "event_id": "EVT-UNK-1",
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": "PAY-UNK",
            "sale_reference": "BCN-UNKNOWN-9999",
            "amount_minor": 100000,
            "currency": "PKR",
        }
    )
    assert unk["outcome"] == "unmatched"

    # Amount mismatch -> review_required
    s_amt = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "edge-amt"},
    ).json()
    res_amt = _send(
        {
            "event_id": "EVT-BAD-AMT",
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": "PAY-BAD-AMT",
            "sale_reference": s_amt["reference"],
            "amount_minor": 150000,
            "currency": "PKR",
        }
    )
    assert res_amt["sale_status"] == "review_required"

    # Currency mismatch -> review_required
    s_cur = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "edge-cur"},
    ).json()
    res_cur = _send(
        {
            "event_id": "EVT-BAD-CUR",
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": "PAY-BAD-CUR",
            "sale_reference": s_cur["reference"],
            "amount_minor": 200000,
            "currency": "ZAR",
        }
    )
    assert res_cur["sale_status"] == "review_required"

    # Late paid webhook arriving after local QR expiry -> review_required
    s_exp = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "edge-exp"},
    ).json()
    db_sale = db_session.get(Sale, uuid.UUID(s_exp["id"]))
    assert db_sale is not None
    db_sale.expires_at = utc_now() - timedelta(minutes=1)
    db_session.commit()

    res_late = _send(
        {
            "event_id": "EVT-LATE-EXP",
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": "PAY-LATE-EXP",
            "sale_reference": s_exp["reference"],
            "amount_minor": 200000,
            "currency": "PKR",
        }
    )
    assert res_late["outcome"] == "flagged_review"
    assert res_late["sale_status"] == "review_required"


@pytest.mark.integration
def test_separate_simulator_triggers_real_webhook_and_respects_prod_guard(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")
    sale = client.post(
        "/api/sales",
        json={"amount_minor": 150000, "idempotency_key": "sim-ui-1"},
    ).json()

    sim_page = client.get(f"/simulator?ref={sale['reference']}")
    assert sim_page.status_code == 200
    assert "External Payment Simulator" in sim_page.text
    csrf = _extract_hidden(sim_page.text, "csrf_token")

    # Bad signature via simulator -> 401 logged in result banner, sale stays pending
    bad_trigger = client.post(
        "/simulator/trigger",
        data={
            "csrf_token": csrf,
            "sale_reference": sale["reference"],
            "action": "invalid_signature",
        },
    )
    assert bad_trigger.status_code == 200
    assert "HTTP <strong>401</strong>" in bad_trigger.text
    assert client.get(f"/api/sales/{sale['id']}").json()["status"] == "pending"

    # Valid Paid via simulator -> 200, sale becomes paid
    paid_trigger = client.post(
        "/simulator/trigger",
        data={
            "csrf_token": csrf,
            "sale_reference": sale["reference"],
            "action": "paid",
        },
    )
    assert paid_trigger.status_code == 200
    assert "HTTP <strong>200</strong>" in paid_trigger.text
    assert client.get(f"/api/sales/{sale['id']}").json()["status"] == "paid"

    # Production APP_ENV blocks simulator (403)
    monkeypatch.setenv("APP_ENV", "production")
    get_settings.cache_clear()
    try:
        assert client.get("/simulator").status_code == 403
        assert (
            client.post(
                "/simulator/trigger",
                data={
                    "csrf_token": csrf,
                    "sale_reference": sale["reference"],
                    "action": "paid",
                },
            ).status_code
            == 403
        )
    finally:
        monkeypatch.delenv("APP_ENV", raising=False)
        get_settings.cache_clear()

    # Non-simulated merchant mode blocks simulator (403)
    merchant = db_session.scalars(
        select(Merchant).where(Merchant.slug == "al-khan-bakery")
    ).one()
    merchant.provider_mode = ProviderMode.SANDBOX.value
    db_session.commit()
    assert client.get("/simulator").status_code == 403


@contextlib.asynccontextmanager
async def _run_ephemeral_server(app):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    port = sock.getsockname()[1]
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started, "Ephemeral uvicorn server failed to start."
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, timeout=5.0)
        finally:
            sock.close()


async def _read_next_sse_data(
    lines_iter, timeout: float = 5.0
) -> dict[str, object]:
    while True:
        line = await asyncio.wait_for(anext(lines_iter), timeout=timeout)
        if line.startswith("data: "):
            return json.loads(line[len("data: ") :])


@pytest.mark.integration
def test_live_sse_stream_delivers_update_and_survives_app_restart(
    db_engine: Engine, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    TestSessionLocal = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        class_=Session,
    )

    def _wire_app():
        application = create_app()

        def override_get_db() -> Generator[Session, None, None]:
            with TestSessionLocal() as session:
                yield session

        application.dependency_overrides[get_db] = override_get_db
        return application

    app_before_restart = _wire_app()
    secret = get_settings().mock_webhook_secret

    async def _run_sse_and_restart() -> None:
        async with _run_ephemeral_server(app_before_restart) as base_url:
            async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as ac:
                login_res = await ac.post(
                    "/login",
                    data={"username": "cashier_gulberg", "password": DEMO_DEFAULT_PASSWORD},
                    follow_redirects=False,
                )
                assert login_res.status_code == 303

                sale_res = await ac.post(
                    "/api/sales",
                    json={"amount_minor": 250000, "idempotency_key": "sse-live-1"},
                )
                assert sale_res.status_code == 201
                sale = sale_res.json()
                sale_id = sale["id"]

                observed_statuses: list[str] = []

                async with ac.stream("GET", f"/cashier/sales/{sale_id}/stream") as stream:
                    assert stream.status_code == 200
                    lines_iter = stream.aiter_lines()

                    # Read initial status event from real HTTP SSE stream
                    first_data = await _read_next_sse_data(lines_iter, timeout=5.0)
                    observed_statuses.append(first_data["status"])
                    assert observed_statuses == ["pending"]

                    # Send signed paid webhook over HTTP while SSE connection stays open
                    wh_payload = json.dumps(
                        {
                            "event_id": "EVT-SSE-LIVE-1",
                            "event_type": "payment.paid",
                            "status": "paid",
                            "provider_payment_id": "MOCKPAY-SSE-LIVE-1",
                            "sale_reference": sale["reference"],
                            "amount_minor": 250000,
                            "currency": "PKR",
                        }
                    ).encode("utf-8")
                    wh_headers = sign_mock_webhook(
                        wh_payload, secret=secret, event_id="EVT-SSE-LIVE-1"
                    )
                    async with httpx.AsyncClient(
                        base_url=base_url, timeout=10.0
                    ) as wh_client:
                        wh_res = await wh_client.post(
                            "/webhooks/mock", content=wh_payload, headers=wh_headers
                        )
                        assert wh_res.status_code == 200

                    # Receive live pushed Paid event on open SSE stream
                    while True:
                        next_data = await _read_next_sse_data(lines_iter, timeout=5.0)
                        observed_statuses.append(next_data["status"])
                        assert (
                            next_data["provider_payment_id"] == "MOCKPAY-SSE-LIVE-1"
                        )
                        if next_data["is_terminal"]:
                            break

                    assert observed_statuses == ["pending", "paid"]

                saved_cookies = ac.cookies

        # Simulate complete app restart with fresh FastAPI app & empty in-memory broker
        app_after_restart = _wire_app()
        async with _run_ephemeral_server(app_after_restart) as base_url_after:
            async with httpx.AsyncClient(
                base_url=base_url_after,
                cookies=saved_cookies,
                timeout=10.0,
            ) as ac_restarted:
                html_after = await ac_restarted.get(f"/cashier/sales/{sale_id}")
                assert html_after.status_code == 200
                assert "Payment Confirmed" in html_after.text
                assert "MOCKPAY-SSE-LIVE-1" in html_after.text

                async with ac_restarted.stream(
                    "GET", f"/cashier/sales/{sale_id}/stream"
                ) as stream_after:
                    assert stream_after.status_code == 200
                    restored_payload = await _read_next_sse_data(
                        stream_after.aiter_lines(), timeout=5.0
                    )
                    assert restored_payload is not None
                    assert restored_payload["status"] == "paid"
                    assert (
                        restored_payload["provider_payment_id"] == "MOCKPAY-SSE-LIVE-1"
                    )

    asyncio.run(_run_sse_and_restart())
