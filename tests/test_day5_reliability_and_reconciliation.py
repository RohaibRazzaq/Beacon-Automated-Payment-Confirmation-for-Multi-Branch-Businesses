"""Day 5 unit and PostgreSQL integration tests for reliability, concurrency, and reconciliation."""

import asyncio
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import timedelta
import json
import re
import socket
import threading
import uuid

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
import uvicorn

from app.adapters.base import (
    QRCreateOutcome,
    QRCreateResult,
)
from app.adapters.mock.adapter import (
    MockProviderAdapter,
    record_simulated_provider_outcome,
    sign_mock_webhook,
)
from app.core.config import Settings, get_settings
from app.core.time import utc_now
from app.db.models.mock_provider import MockProviderTransaction
from app.db.models.payment_event import EventProcessingStatus, PaymentEvent
from app.db.models.reconciliation import (
    ReconciliationTask,
    ReconciliationTaskStatus,
    ReconciliationTaskType,
)
from app.db.models.sale import Sale, SaleStatus
from app.db.session import get_db
from app.main import create_app
from app.services.reconciliation_worker import (
    compute_backoff_seconds,
    enqueue_reconciliation_task,
    process_due_reconciliation_tasks,
    reconcile_ambiguous_creation,
    recover_stale_running_tasks,
    run_merchant_reconciliation_sweep,
)
from app.services.sale_lifecycle import SaleTransitionError, apply_creation_reconciliation
from app.services.webhook_service import ingest_provider_webhook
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


def _send_webhook(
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
    assert resp.status_code == 200
    return resp.json()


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


@pytest.mark.unit
def test_backoff_calculation_is_bounded_and_monotonic() -> None:
    delays = [
        compute_backoff_seconds(attempt, base_seconds=5, max_seconds=60)
        for attempt in range(1, 8)
    ]
    assert delays == [5, 10, 20, 40, 60, 60, 60]
    assert compute_backoff_seconds(0, base_seconds=0, max_seconds=0) == 1


@pytest.mark.unit
def test_apply_creation_reconciliation_guards_existing_qr_and_statuses() -> None:
    created_res = QRCreateResult(
        outcome=QRCreateOutcome.CREATED,
        provider_qr_id="MOCKQR-NEW",
        qr_payload="BEACON-SIMULATED-RAAST|REF=R1",
        expires_at=utc_now() + timedelta(minutes=15),
        raw_response={},
    )
    decision_ok = apply_creation_reconciliation(
        current_status=SaleStatus.REVIEW_REQUIRED,
        existing_provider_qr_id=None,
        result=created_res,
    )
    assert decision_ok.next_status == SaleStatus.PENDING
    assert decision_ok.should_update is True

    rejected_res = QRCreateResult(
        outcome=QRCreateOutcome.REJECTED,
        provider_qr_id=None,
        qr_payload=None,
        expires_at=None,
        raw_response={},
        error_message="Rejected by provider",
    )
    decision_rej = apply_creation_reconciliation(
        current_status=SaleStatus.REVIEW_REQUIRED,
        existing_provider_qr_id=None,
        result=rejected_res,
    )
    assert decision_rej.next_status == SaleStatus.CREATION_FAILED
    assert decision_rej.should_update is True

    # Must NEVER recover a review_required sale that already owns a provider_qr_id
    with pytest.raises(SaleTransitionError, match="already has a provider QR ID"):
        apply_creation_reconciliation(
            current_status=SaleStatus.REVIEW_REQUIRED,
            existing_provider_qr_id="MOCKQR-EXISTING",
            result=created_res,
        )

    for forbidden_status in (SaleStatus.PAID, SaleStatus.PENDING, SaleStatus.EXPIRED):
        with pytest.raises(SaleTransitionError):
            apply_creation_reconciliation(
                current_status=forbidden_status,
                existing_provider_qr_id=None,
                result=created_res,
            )


@pytest.mark.integration
def test_concurrent_webhooks_same_sale_and_reused_payment_id_preserve_invariants(
    client: TestClient, db_engine: Engine, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")

    sale_a = client.post(
        "/api/sales",
        json={"amount_minor": 200000, "idempotency_key": "conc-same-a"},
    ).json()
    sale_b1 = client.post(
        "/api/sales",
        json={"amount_minor": 250000, "idempotency_key": "conc-replay-b1"},
    ).json()
    sale_b2 = client.post(
        "/api/sales",
        json={"amount_minor": 250000, "idempotency_key": "conc-replay-b2"},
    ).json()

    secret = get_settings().mock_webhook_secret
    settings = Settings(_env_file=None, mock_webhook_secret=secret)
    ThreadSessionLocal = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        class_=Session,
    )

    # Burst A: 6 simultaneous webhooks targeting the SAME sale_a
    burst_a_specs = [
        ("EVT-BURST-DUP-1", "payment.paid", "paid", "MOCKPAY-BURST-A"),
        ("EVT-BURST-DUP-1", "payment.paid", "paid", "MOCKPAY-BURST-A"),
        ("EVT-BURST-DUP-2", "payment.paid", "paid", "MOCKPAY-BURST-A"),
        ("EVT-BURST-PEND", "payment.pending", "pending", None),
        ("EVT-BURST-FAIL", "payment.failed", "failed", None),
        ("EVT-BURST-CONFLICT", "payment.paid", "paid", "MOCKPAY-BURST-OTHER"),
    ]
    barrier_a = threading.Barrier(len(burst_a_specs))

    def _deliver_a(spec: tuple[str, str, str, str | None]) -> str:
        ev_id, ev_type, st, pid = spec
        raw = json.dumps(
            {
                "event_id": ev_id,
                "event_type": ev_type,
                "status": st,
                "sale_reference": sale_a["reference"],
                "provider_payment_id": pid,
                "amount_minor": 200000,
                "currency": "PKR",
            }
        ).encode("utf-8")
        headers = sign_mock_webhook(raw, secret=secret, event_id=ev_id)
        barrier_a.wait(timeout=5.0)
        with ThreadSessionLocal() as sess:
            res = ingest_provider_webhook(
                sess,
                provider_key="mock",
                headers=headers,
                raw_body=raw,
                settings=settings,
            )
            return res.outcome

    with ThreadPoolExecutor(max_workers=len(burst_a_specs)) as pool:
        outcomes_a = list(pool.map(_deliver_a, burst_a_specs))

    assert outcomes_a.count(EventProcessingStatus.PROCESSED.value) == 1
    assert "duplicate_ignored" in outcomes_a

    db_session.expire_all()
    fresh_a = db_session.get(Sale, uuid.UUID(sale_a["id"]))
    assert fresh_a is not None
    assert fresh_a.status == SaleStatus.PAID.value
    assert fresh_a.provider_payment_id == "MOCKPAY-BURST-A"

    # Burst B: 2 simultaneous webhooks attempting to use ONE provider_payment_id on TWO sales
    barrier_b = threading.Barrier(2)

    def _deliver_b(target_item: tuple[dict[str, object], str]) -> str:
        target_sale, ev_id = target_item
        raw = json.dumps(
            {
                "event_id": ev_id,
                "event_type": "payment.paid",
                "status": "paid",
                "sale_reference": target_sale["reference"],
                "provider_payment_id": "MOCKPAY-SHARED-RACE",
                "amount_minor": 250000,
                "currency": "PKR",
            }
        ).encode("utf-8")
        headers = sign_mock_webhook(raw, secret=secret, event_id=ev_id)
        barrier_b.wait(timeout=5.0)
        with ThreadSessionLocal() as sess:
            res = ingest_provider_webhook(
                sess,
                provider_key="mock",
                headers=headers,
                raw_body=raw,
                settings=settings,
            )
            return res.sale_status or ""

    with ThreadPoolExecutor(max_workers=2) as pool:
        final_statuses = list(
            pool.map(_deliver_b, [(sale_b1, "EVT-RACE-B1"), (sale_b2, "EVT-RACE-B2")])
        )

    assert sorted(final_statuses) == [
        SaleStatus.PAID.value,
        SaleStatus.REVIEW_REQUIRED.value,
    ]


@pytest.mark.integration
def test_out_of_order_events_cannot_overwrite_paid_and_preserve_audit_log(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_dha")
    sale = client.post(
        "/api/sales",
        json={"amount_minor": 180000, "idempotency_key": "ooo-seq-1"},
    ).json()

    secret = get_settings().mock_webhook_secret
    first = _send_webhook(
        client,
        secret,
        event_id="EVT-OOO-PAID",
        event_type="payment.paid",
        status="paid",
        sale_reference=sale["reference"],
        provider_payment_id="MOCKPAY-OOO-1",
        amount_minor=180000,
    )
    assert first["sale_status"] == "paid"

    for idx, (ev_type, st, pid) in enumerate(
        (
            ("payment.pending", "pending", None),
            ("payment.failed", "failed", None),
            ("payment.expired", "expired", None),
            ("payment.paid", "paid", "MOCKPAY-OOO-LATE-OTHER"),
        ),
        start=1,
    ):
        resp = _send_webhook(
            client,
            secret,
            event_id=f"EVT-OOO-AFTER-{idx}",
            event_type=ev_type,
            status=st,
            sale_reference=sale["reference"],
            provider_payment_id=pid,
            amount_minor=180000,
        )
        assert resp["sale_status"] == "paid"

    latest = client.get(f"/api/sales/{sale['id']}").json()
    assert latest["status"] == "paid"
    assert latest["provider_payment_id"] == "MOCKPAY-OOO-1"

    stored_events = db_session.scalars(
        select(PaymentEvent).where(PaymentEvent.sale_id == uuid.UUID(sale["id"]))
    ).all()
    assert len(stored_events) == 5


@pytest.mark.integration
def test_ambiguous_qr_creation_reconciles_existing_provider_qr_before_retrying(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")

    # Case A: provider created QR in ledger before connection timed out
    orig_create = MockProviderAdapter.create_dynamic_qr
    case_a_calls = {"count": 0}

    def timeout_after_ledger_write(self, request):
        case_a_calls["count"] += 1
        orig_create(self, request)
        raise TimeoutError("Provider socket timeout after creating QR")

    monkeypatch.setattr(MockProviderAdapter, "create_dynamic_qr", timeout_after_ledger_write)
    sale_a = client.post(
        "/api/sales",
        json={"amount_minor": 210000, "idempotency_key": "ambig-a-1"},
    ).json()
    monkeypatch.undo()

    assert sale_a["status"] == SaleStatus.REVIEW_REQUIRED.value
    assert sale_a["provider_qr_id"] is None
    assert case_a_calls["count"] == 1

    # Verify create_dynamic_qr is NOT called again during creation reconciliation!
    def fail_if_recreated(self, request):
        case_a_calls["count"] += 1
        raise AssertionError("create_dynamic_qr must not be called when status lookup finds QR")

    monkeypatch.setattr(MockProviderAdapter, "create_dynamic_qr", fail_if_recreated)
    res_a = reconcile_ambiguous_creation(db_session, sale_id=uuid.UUID(sale_a["id"]))
    monkeypatch.undo()

    assert res_a.action == "recovered_from_provider"
    assert res_a.created_new_at_provider is False
    assert res_a.sale_status == SaleStatus.PENDING.value
    assert case_a_calls["count"] == 1

    recovered_sale_a = client.get(f"/api/sales/{sale_a['id']}").json()
    assert recovered_sale_a["status"] == "pending"
    assert recovered_sale_a["provider_qr_id"].startswith("MOCKQR-")

    # Case B: provider never received request before timeout -> check status first, then retry with same idempotency_key
    def timeout_before_ledger_write(self, request):
        raise TimeoutError("Provider unreachable before QR write")

    monkeypatch.setattr(MockProviderAdapter, "create_dynamic_qr", timeout_before_ledger_write)
    sale_b = client.post(
        "/api/sales",
        json={"amount_minor": 220000, "idempotency_key": "ambig-b-1"},
    ).json()
    monkeypatch.undo()

    assert sale_b["status"] == SaleStatus.REVIEW_REQUIRED.value
    queued_b = db_session.scalars(
        select(ReconciliationTask).where(ReconciliationTask.sale_id == uuid.UUID(sale_b["id"]))
    ).one()
    assert queued_b.task_type == ReconciliationTaskType.RECONCILE_CREATION.value
    assert queued_b.status == ReconciliationTaskStatus.QUEUED.value

    sweep = process_due_reconciliation_tasks(db_session)
    assert sweep.recovered_creation == 1
    ledger_b = db_session.scalars(
        select(MockProviderTransaction).where(
            MockProviderTransaction.sale_reference == sale_b["reference"]
        )
    ).one()
    assert ledger_b.idempotency_key == "ambig-b-1"
    assert client.get(f"/api/sales/{sale_b['id']}").json()["status"] == "pending"

    # Case C: provider persisted QR AND customer already paid silently before ambiguous creation is resolved
    def timeout_after_write_c(self, request):
        orig_create(self, request)
        raise TimeoutError("Timed out after QR creation")

    monkeypatch.setattr(MockProviderAdapter, "create_dynamic_qr", timeout_after_write_c)
    sale_c = client.post(
        "/api/sales",
        json={"amount_minor": 240000, "idempotency_key": "ambig-c-1"},
    ).json()
    monkeypatch.undo()

    record_simulated_provider_outcome(
        db_session,
        sale_reference=sale_c["reference"],
        status="paid",
        provider_payment_id="MOCKPAY-AMBIG-C-PAID",
    )
    res_c = reconcile_ambiguous_creation(db_session, sale_id=uuid.UUID(sale_c["id"]))
    assert res_c.action == "recovered_from_provider"
    assert res_c.sale_status == SaleStatus.PAID.value


@pytest.mark.integration
def test_worker_restart_stale_task_recovery_and_bounded_exhaustion(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")

    stale_sale = client.post(
        "/api/sales",
        json={"amount_minor": 120000, "idempotency_key": "worker-stale-1"},
    ).json()
    record_simulated_provider_outcome(
        db_session,
        sale_reference=stale_sale["reference"],
        status="paid",
        provider_payment_id="MOCKPAY-STALE-1",
    )
    stale_task = ReconciliationTask(
        sale_id=uuid.UUID(stale_sale["id"]),
        task_type=ReconciliationTaskType.POLL_STATUS.value,
        status=ReconciliationTaskStatus.RUNNING.value,
        attempt_count=1,
        max_attempts=5,
        next_run_at=utc_now() - timedelta(minutes=10),
        updated_at=utc_now() - timedelta(minutes=5),
    )
    db_session.add(stale_task)
    db_session.commit()

    recovered_count = recover_stale_running_tasks(db_session, stale_after_seconds=60)
    assert recovered_count == 1
    db_session.refresh(stale_task)
    assert stale_task.status == ReconciliationTaskStatus.QUEUED.value

    sweep_stale = process_due_reconciliation_tasks(db_session)
    assert sweep_stale.recovered_paid == 1
    db_session.refresh(stale_task)
    assert stale_task.status == ReconciliationTaskStatus.COMPLETED.value

    # Now verify bounded retries and clean exhaustion on repeated provider timeouts
    failing_sale = client.post(
        "/api/sales",
        json={"amount_minor": 130000, "idempotency_key": "worker-exhaust-1"},
    ).json()
    bounded_task, created = enqueue_reconciliation_task(
        db_session,
        sale_id=uuid.UUID(failing_sale["id"]),
        task_type=ReconciliationTaskType.POLL_STATUS,
        max_attempts=3,
    )
    assert created is True

    def always_timeout(self, lookup):
        raise TimeoutError("Provider status endpoint timed out")

    monkeypatch.setattr(MockProviderAdapter, "get_payment_status", always_timeout)
    try:
        # Attempt 1 -> queued with backoff
        s1 = process_due_reconciliation_tasks(db_session, backoff_base_seconds=5)
        assert s1.error_requeued == 1
        db_session.refresh(bounded_task)
        assert bounded_task.attempt_count == 1
        assert bounded_task.status == ReconciliationTaskStatus.QUEUED.value
        assert bounded_task.next_run_at > utc_now()

        # Fast-forward timer -> Attempt 2 -> queued with larger backoff
        bounded_task.next_run_at = utc_now() - timedelta(seconds=1)
        db_session.commit()
        s2 = process_due_reconciliation_tasks(db_session, backoff_base_seconds=5)
        assert s2.error_requeued == 1
        db_session.refresh(bounded_task)
        assert bounded_task.attempt_count == 2
        assert bounded_task.status == ReconciliationTaskStatus.QUEUED.value

        # Fast-forward timer -> Attempt 3 == max_attempts -> EXHAUSTED
        bounded_task.next_run_at = utc_now() - timedelta(seconds=1)
        db_session.commit()
        s3 = process_due_reconciliation_tasks(db_session, backoff_base_seconds=5)
        assert s3.exhausted == 1
        db_session.refresh(bounded_task)
        assert bounded_task.attempt_count == 3
        assert bounded_task.status == ReconciliationTaskStatus.EXHAUSTED.value
        assert "timed out" in (bounded_task.last_error or "").lower()
    finally:
        monkeypatch.undo()


@pytest.mark.integration
def test_provider_disagreements_are_recorded_without_overwriting_paid(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    _login_client(client, "cashier_gulberg")

    paid_sale = client.post(
        "/api/sales",
        json={"amount_minor": 300000, "idempotency_key": "disagree-paid-1"},
    ).json()
    exp_sale = client.post(
        "/api/sales",
        json={"amount_minor": 140000, "idempotency_key": "disagree-exp-1"},
    ).json()

    secret = get_settings().mock_webhook_secret
    _send_webhook(
        client,
        secret,
        event_id="EVT-DISAGREE-PAID-1",
        event_type="payment.paid",
        status="paid",
        sale_reference=paid_sale["reference"],
        provider_payment_id="MOCKPAY-DISAGREE-1",
        amount_minor=300000,
    )
    # Provider status now disagrees (reports 'failed' for paid_sale, and 'expired' for exp_sale)
    record_simulated_provider_outcome(
        db_session, sale_reference=paid_sale["reference"], status="failed"
    )
    record_simulated_provider_outcome(
        db_session, sale_reference=exp_sale["reference"], status="expired"
    )
    enqueue_reconciliation_task(
        db_session,
        sale_id=uuid.UUID(paid_sale["id"]),
        task_type=ReconciliationTaskType.POLL_STATUS,
    )

    merchant_id = db_session.get(Sale, uuid.UUID(paid_sale["id"])).merchant_id
    sweep = run_merchant_reconciliation_sweep(db_session, merchant_id=merchant_id)

    assert sweep.mismatches_count == 1
    assert sweep.recovered_expired == 1
    assert len(sweep.disagreements) == 1
    assert sweep.disagreements[0].sale_reference == paid_sale["reference"]
    assert "status" in sweep.disagreements[0].mismatches

    # Paid status preserved intact!
    assert client.get(f"/api/sales/{paid_sale['id']}").json()["status"] == "paid"
    assert client.get(f"/api/sales/{exp_sale['id']}").json()["status"] == "expired"

    disagree_event = db_session.scalars(
        select(PaymentEvent).where(
            PaymentEvent.sale_id == uuid.UUID(paid_sale["id"]),
            PaymentEvent.event_type == "status_lookup.disagreement",
        )
    ).one()
    assert disagree_event.processing_status == EventProcessingStatus.FLAGGED_REVIEW.value


@pytest.mark.integration
def test_cashier_sse_reconnect_recovers_state_after_disconnect_and_worker_recovery(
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
    app = create_app()

    def override_get_db() -> Generator[Session, None, None]:
        with TestSessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db

    async def _run_disconnect_and_reconnect() -> None:
        async with _run_ephemeral_server(app) as base_url:
            async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as ac:
                login_res = await ac.post(
                    "/login",
                    data={"username": "cashier_gulberg", "password": DEMO_DEFAULT_PASSWORD},
                    follow_redirects=False,
                )
                assert login_res.status_code == 303

                sale_res = await ac.post(
                    "/api/sales",
                    json={"amount_minor": 260000, "idempotency_key": "sse-reconn-d5"},
                )
                assert sale_res.status_code == 201
                sale = sale_res.json()
                sale_id = sale["id"]

                # First SSE session reads pending, then disconnects
                async with ac.stream("GET", f"/cashier/sales/{sale_id}/stream") as stream1:
                    assert stream1.status_code == 200
                    initial = await _read_next_sse_data(stream1.aiter_lines(), timeout=5.0)
                    assert initial["status"] == "pending"

                # While cashier SSE is disconnected, customer pays silently (dropped webhook)
                # and reconciliation sweep recovers payment
                with TestSessionLocal() as worker_db:
                    record_simulated_provider_outcome(
                        worker_db,
                        sale_reference=sale["reference"],
                        status="paid",
                        provider_payment_id="MOCKPAY-RECONN-D5",
                    )
                    sale_row = worker_db.get(Sale, uuid.UUID(sale_id))
                    assert sale_row is not None
                    sweep = run_merchant_reconciliation_sweep(
                        worker_db, merchant_id=sale_row.merchant_id
                    )
                    assert sweep.recovered_paid == 1

                # Cashier reconnects SSE stream and immediately receives authoritative PAID state
                async with ac.stream("GET", f"/cashier/sales/{sale_id}/stream") as stream2:
                    assert stream2.status_code == 200
                    reconnected = await _read_next_sse_data(
                        stream2.aiter_lines(), timeout=5.0
                    )
                    assert reconnected["status"] == "paid"
                    assert reconnected["provider_payment_id"] == "MOCKPAY-RECONN-D5"
                    assert reconnected["is_terminal"] is True

    asyncio.run(_run_disconnect_and_reconnect())


@pytest.mark.integration
def test_admin_reconciliation_sweep_endpoints_enforce_rbac_and_csrf(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))

    # Unauthenticated blocked
    assert client.post("/dashboard/reconcile-outstanding").status_code == 401
    assert (
        client.post(
            "/admin/reconcile-sweep",
            data={"csrf_token": "x"},
            follow_redirects=False,
        ).status_code
        == 303
    )

    # Cashier creates a sale that receives a silent payment (dropped webhook)
    _login_client(client, "cashier_gulberg")
    sale = client.post(
        "/api/sales",
        json={"amount_minor": 195000, "idempotency_key": "admin-sweep-1"},
    ).json()
    record_simulated_provider_outcome(
        db_session,
        sale_reference=sale["reference"],
        status="paid",
        provider_payment_id="MOCKPAY-ADMIN-SWEEP",
    )

    # Cashier forbidden on admin sweep endpoints
    assert client.post("/dashboard/reconcile-outstanding").status_code == 403
    assert (
        client.post(
            "/admin/reconcile-sweep",
            data={"csrf_token": "x"},
            follow_redirects=False,
        ).status_code
        == 403
    )

    # Admin without valid CSRF rejected (403)
    client.cookies.clear()
    _login_client(client, "admin")
    assert (
        client.post(
            "/admin/reconcile-sweep",
            data={"csrf_token": "invalid-token"},
            follow_redirects=False,
        ).status_code
        == 403
    )

    # Admin HTML sweep recovers dropped silent payment cleanly
    admin_html = client.get("/admin").text
    csrf = _extract_csrf(admin_html)
    sweep_page = client.post(
        "/admin/reconcile-sweep",
        data={"csrf_token": csrf},
    )
    assert sweep_page.status_code == 200
    assert "Reconciliation Sweep Complete" in sweep_page.text
    assert "Recovered paid: 1" in sweep_page.text

    # Re-running via JSON API returns clean summary without double counting
    api_sweep = client.post("/dashboard/reconcile-outstanding")
    assert api_sweep.status_code == 200
    assert api_sweep.json()["sweep"]["recovered_paid"] == 0
