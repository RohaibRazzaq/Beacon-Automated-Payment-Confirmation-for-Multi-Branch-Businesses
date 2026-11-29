"""Repeatable two-rehearsal runner proving clean Day 6 demo flow over live HTTP/SSE."""

import asyncio
from collections.abc import Generator
import contextlib
import json
import os
from pathlib import Path
import re
import socket
import sys

from alembic import command
from alembic.config import Config
import httpx
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
import uvicorn

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.core.config import Settings, get_settings
from app.core.time import to_pkt, utc_now
from app.db.models.branch import Branch
from app.db.models.sale import Sale
from app.db.session import get_db
from app.main import create_app
from scripts.reset_demo import reset_demo_environment
from scripts.seed_demo import DEMO_DEFAULT_PASSWORD


def _resolve_test_db_url() -> str:
    raw = os.environ.get("TEST_DATABASE_URL") or get_settings().test_database_url
    parsed = make_url(raw)
    if not parsed.database or not parsed.database.endswith("_test"):
        raise RuntimeError(
            f"Refusing to run rehearsal against non-test DB: {parsed.database!r}"
        )
    return raw


def _extract_hidden(html: str, field_name: str) -> str:
    match = re.search(rf'name="{re.escape(field_name)}"\s+value="([^"]+)"', html)
    assert match is not None, f"Missing hidden field {field_name!r}."
    return match.group(1)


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


async def run_single_rehearsal(
    SessionLocalFactory: sessionmaker[Session],
    *,
    database_url: str,
    rehearsal_number: int,
) -> dict[str, object]:
    """Execute one full clean-reset rehearsal with 2 cashiers, simulator, SSE, and admin."""
    safe_settings = Settings(_env_file=None, app_env="development")
    with SessionLocalFactory() as db:
        reset_summary = reset_demo_environment(
            db, settings=safe_settings, database_url=database_url
        )
        assert reset_summary["sales_after_reset"] == 0
        branches = {b.code: str(b.id) for b in db.scalars(select(Branch)).all()}
        assert "BR-01" in branches and "BR-02" in branches

    app = create_app()

    def override_get_db() -> Generator[Session, None, None]:
        with SessionLocalFactory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db

    async with _run_ephemeral_server(app) as base_url:
        async with (
            httpx.AsyncClient(base_url=base_url, timeout=10.0) as gulberg,
            httpx.AsyncClient(base_url=base_url, timeout=10.0) as dha,
            httpx.AsyncClient(base_url=base_url, timeout=10.0) as admin,
        ):
            for client_obj, username in (
                (gulberg, "cashier_gulberg"),
                (dha, "cashier_dha"),
                (admin, "admin"),
            ):
                resp = await client_obj.post(
                    "/login",
                    data={"username": username, "password": DEMO_DEFAULT_PASSWORD},
                    follow_redirects=False,
                )
                assert resp.status_code == 303, f"Login failed for {username}"

            # 1. Gulberg creates PKR 2,000.00 sale via HTML form
            g_home = await gulberg.get("/cashier")
            assert g_home.status_code == 200
            assert "SIMULATED PAYMENTS" in g_home.text
            g_csrf = _extract_hidden(g_home.text, "csrf_token")
            g_idem = _extract_hidden(g_home.text, "idempotency_key")

            g_create = await gulberg.post(
                "/cashier/sales",
                data={
                    "amount_pkr": "2000",
                    "idempotency_key": g_idem,
                    "csrf_token": g_csrf,
                },
                follow_redirects=False,
            )
            assert g_create.status_code == 303
            g_detail_path = g_create.headers["location"]
            g_sale_id = g_detail_path.rsplit("/", 1)[-1]

            g_detail = await gulberg.get(g_detail_path)
            assert g_detail.status_code == 200
            assert "SIMULATED QR" in g_detail.text
            assert "<svg" in g_detail.text
            assert "Counter Guidance:" in g_detail.text
            g_ref_match = re.search(
                r'id="sale-reference">(BCN-BR-01-[A-Z0-9-]+)<', g_detail.text
            )
            assert g_ref_match is not None
            g_ref = g_ref_match.group(1)

            # 2. Simultaneous equal-amount PKR 2,000.00 sale at DHA + strict isolation
            d_home = await dha.get("/cashier")
            assert d_home.status_code == 200
            d_csrf = _extract_hidden(d_home.text, "csrf_token")
            d_idem = _extract_hidden(d_home.text, "idempotency_key")

            d_create = await dha.post(
                "/cashier/sales",
                data={
                    "amount_pkr": "2000",
                    "idempotency_key": d_idem,
                    "csrf_token": d_csrf,
                },
                follow_redirects=False,
            )
            assert d_create.status_code == 303
            d_sale_id = d_create.headers["location"].rsplit("/", 1)[-1]
            d_sale = (await dha.get(f"/api/sales/{d_sale_id}")).json()
            assert d_sale["status"] == "pending"
            assert (await dha.get(f"/api/sales/{g_sale_id}")).status_code == 403

            # 3. Gulberg streams live SSE while Simulator confirms Gulberg only
            async with gulberg.stream("GET", f"/cashier/sales/{g_sale_id}/stream") as stream:
                assert stream.status_code == 200
                lines = stream.aiter_lines()
                initial = await _read_next_sse_data(lines, timeout=5.0)
                assert initial["status"] == "pending"

                sim_page = await admin.get(f"/simulator?ref={g_ref}")
                assert sim_page.status_code == 200
                sim_csrf = _extract_hidden(sim_page.text, "csrf_token")

                trigger_g = await admin.post(
                    "/simulator/trigger",
                    data={
                        "csrf_token": sim_csrf,
                        "sale_reference": g_ref,
                        "action": "paid",
                    },
                )
                assert trigger_g.status_code == 200

                live_paid = await _read_next_sse_data(lines, timeout=5.0)
                assert live_paid["status"] == "paid"
                assert live_paid["is_terminal"] is True

            # DHA must remain untouched/pending
            assert (await dha.get(f"/api/sales/{d_sale_id}")).json()["status"] == "pending"

            # 4. DHA payment webhook dropped -> Admin Reconciliation Sweep recovers it cleanly
            sim_dha = await admin.get(f"/simulator?ref={d_sale['reference']}")
            sim_dha_csrf = _extract_hidden(sim_dha.text, "csrf_token")
            trigger_d_silent = await admin.post(
                "/simulator/trigger",
                data={
                    "csrf_token": sim_dha_csrf,
                    "sale_reference": d_sale["reference"],
                    "action": "paid_silent",
                },
            )
            assert trigger_d_silent.status_code == 200

            admin_page = await admin.get("/admin")
            assert admin_page.status_code == 200
            assert "PKR 2,000.00" in admin_page.text
            admin_csrf = _extract_hidden(admin_page.text, "csrf_token")

            sweep_html = await admin.post(
                "/admin/reconcile-sweep",
                data={"csrf_token": admin_csrf},
            )
            assert sweep_html.status_code == 200
            assert "Recovered paid: 1" in sweep_html.text

            # 5. Verify Head Office totals & filters after both counters settle
            summary_all = (await admin.get("/dashboard/summary")).json()
            assert summary_all["summary"]["paid_total_minor"] == 400000
            assert summary_all["summary"]["paid_total_formatted"] == "PKR 4,000.00"
            assert summary_all["summary"]["paid_count"] == 2

            summary_br01 = (
                await admin.get(f"/dashboard/summary?branch_id={branches['BR-01']}")
            ).json()
            assert summary_br01["summary"]["paid_total_minor"] == 200000

            today_pkt = to_pkt(utc_now()).date().isoformat()
            summary_today = (
                await admin.get(f"/dashboard/summary?date={today_pkt}")
            ).json()
            assert summary_today["summary"]["paid_total_minor"] == 400000

    with SessionLocalFactory() as db:
        total_sales = int(db.scalar(select(func.count()).select_from(Sale)) or 0)
        assert total_sales == 2

    return {
        "rehearsal": rehearsal_number,
        "gulberg_ref": g_ref,
        "dha_ref": d_sale["reference"],
        "grand_paid_formatted": summary_all["summary"]["paid_total_formatted"],
        "br01_filtered_formatted": summary_br01["summary"]["paid_total_formatted"],
        "mode": "simulated",
    }


def main() -> int:
    test_url = _resolve_test_db_url()
    mig_url = (
        make_url(test_url)
        .update_query_dict({"connect_timeout": "3"})
        .render_as_string(hide_password=False)
    )
    prev = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = mig_url
    try:
        command.upgrade(Config(str(ROOT_DIR / "alembic.ini")), "head")
    finally:
        if prev is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev

    engine = create_engine(
        test_url,
        pool_pre_ping=True,
        future=True,
        connect_args={
            "connect_timeout": 3,
            "options": "-c lock_timeout=5000 -c statement_timeout=10000",
        },
    )
    SessionLocalFactory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        class_=Session,
    )

    try:
        results = []
        for idx in (1, 2):
            res = asyncio.run(
                run_single_rehearsal(
                    SessionLocalFactory, database_url=test_url, rehearsal_number=idx
                )
            )
            results.append(res)
            print(
                f"Rehearsal {idx} PASS | BR-01={res['gulberg_ref']} | "
                f"BR-02={res['dha_ref']} | Total={res['grand_paid_formatted']} | "
                f"Filtered BR-01={res['br01_filtered_formatted']} | Mode=SIMULATED"
            )
    finally:
        engine.dispose()

    print("Both consecutive Day 6 rehearsals passed cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
