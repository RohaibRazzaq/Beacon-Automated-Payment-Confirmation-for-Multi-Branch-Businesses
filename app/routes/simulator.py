"""Separate payment simulator panel sending real signed webhooks to /webhooks/mock."""

import json
import uuid

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.adapters.mock.adapter import (
    MOCK_HEADER_SIGNATURE,
    record_simulated_provider_outcome,
    sign_mock_webhook,
)
from app.core.config import get_settings
from app.core.security import generate_csrf_token, verify_csrf_token
from app.core.time import format_pkt, utc_now
from app.db.models.merchant import ProviderMode
from app.db.models.mock_provider import MockProviderTransaction
from app.db.models.payment_event import PaymentEvent
from app.db.models.sale import Sale
from app.db.models.user import UserRole, UserSession
from app.db.session import get_db
from app.services.auth_service import get_optional_session
from app.services.event_stream import serialize_sale_state
from app.services.sale_service import list_simulated_sales

router = APIRouter(prefix="/simulator", tags=["simulator"])


def _home_for_user(user_session: UserSession) -> str:
    return "/admin" if user_session.user.role == UserRole.ADMIN.value else "/cashier"


def _simulator_forbidden_response(
    request: Request, user_session: UserSession, message: str
) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="errors/forbidden.html",
        context={
            "page_title": "Simulator Disabled — Beacon",
            "message": message,
            "home_url": _home_for_user(user_session),
            "user": user_session.user,
            "merchant": user_session.user.merchant,
        },
        status_code=403,
    )


def _check_simulator_guard(
    request: Request, user_session: UserSession | None
) -> HTMLResponse | RedirectResponse | None:
    if user_session is None:
        return RedirectResponse(url="/login", status_code=303)
    settings = get_settings()
    if settings.app_env.strip().lower() == "production":
        return _simulator_forbidden_response(
            request,
            user_session,
            "Simulator controls are disabled in production environments.",
        )
    merchant = user_session.user.merchant
    if (
        merchant.provider_mode != ProviderMode.SIMULATED.value
        or merchant.provider_key != "mock"
    ):
        return _simulator_forbidden_response(
            request,
            user_session,
            "Simulator controls are only available for simulated mock-provider merchants.",
        )
    return None


def _render_simulator_page(
    request: Request,
    db: Session,
    user_session: UserSession,
    *,
    selected_ref: str = "",
    trigger_result: dict[str, object] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    settings = get_settings()
    merchant = user_session.user.merchant
    sales = list_simulated_sales(db, merchant_id=merchant.id)
    serialized_sales = [serialize_sale_state(s) for s in sales]
    refs = [s["reference"] for s in serialized_sales]
    ledger_by_ref: dict[str, MockProviderTransaction] = {}
    if refs:
        ledger_rows = db.scalars(
            select(MockProviderTransaction).where(
                MockProviderTransaction.sale_reference.in_(refs)
            )
        ).all()
        ledger_by_ref = {row.sale_reference: row for row in ledger_rows}
    for item in serialized_sales:
        tx = ledger_by_ref.get(item["reference"])
        item["provider_session_token"] = tx.session_token if tx else "—"
        item["provider_ledger_status"] = tx.status if tx else "—"
    if not selected_ref and serialized_sales:
        selected_ref = serialized_sales[0]["reference"]

    events = list(
        db.scalars(
            select(PaymentEvent)
            .where(
                or_(
                    PaymentEvent.merchant_id == merchant.id,
                    PaymentEvent.merchant_id.is_(None),
                )
            )
            .order_by(PaymentEvent.received_at.desc())
            .limit(15)
        ).all()
    )
    serialized_events = [
        {
            "provider_event_id": ev.provider_event_id,
            "provider_payment_id": ev.provider_payment_id or "—",
            "sale_reference": ev.sale_reference or "—",
            "event_type": ev.event_type,
            "signature_valid": ev.signature_valid,
            "processing_status": ev.processing_status,
            "processing_note": ev.processing_note or "",
            "received_at_pkt": format_pkt(ev.received_at),
        }
        for ev in events
    ]
    csrf_token = generate_csrf_token(user_session.token_hash, settings.session_secret)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="simulator/index.html",
        context={
            "page_title": "External Raast Simulator — Beacon",
            "user": user_session.user,
            "merchant": merchant,
            "csrf_token": csrf_token,
            "sales": serialized_sales,
            "events": serialized_events,
            "selected_ref": selected_ref,
            "trigger_result": trigger_result,
            "home_url": _home_for_user(user_session),
        },
        status_code=status_code,
    )


@router.get("", response_model=None)
@router.get("/", response_model=None)
def simulator_home(
    request: Request,
    ref: str = "",
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    """Render the separate external Raast simulator console."""
    guard = _check_simulator_guard(request, user_session)
    if guard is not None:
        return guard
    assert user_session is not None
    return _render_simulator_page(
        request, db, user_session, selected_ref=ref.strip()
    )


@router.post("/trigger", response_model=None)
async def simulator_trigger_event(
    request: Request,
    sale_reference: str = Form(default=""),
    action: str = Form(default="paid"),
    custom_event_id: str = Form(default=""),
    custom_payment_id: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    """Send a real HTTP webhook into POST /webhooks/mock mimicking Raast confirmation."""
    guard = _check_simulator_guard(request, user_session)
    if guard is not None:
        return guard
    assert user_session is not None

    settings = get_settings()
    if not verify_csrf_token(
        user_session.token_hash, settings.session_secret, csrf_token
    ):
        return _simulator_forbidden_response(
            request,
            user_session,
            "Invalid or missing security token. Please refresh and try again.",
        )

    clean_ref = sale_reference.strip()
    clean_action = action.strip().lower()
    merchant = user_session.user.merchant
    sale = db.scalars(
        select(Sale).where(
            Sale.merchant_id == merchant.id,
            Sale.reference == clean_ref,
        )
    ).first()

    expected_amount_minor = sale.amount_minor if sale is not None else 200000
    event_id = custom_event_id.strip() or f"MOCKEVT-{uuid.uuid4().hex[:10].upper()}"
    payment_id = (
        custom_payment_id.strip() or f"MOCKPAY-{uuid.uuid4().hex[:10].upper()}"
    )
    now = utc_now()

    if clean_action == "paid_silent":
        record_simulated_provider_outcome(
            db,
            sale_reference=clean_ref,
            status="paid",
            provider_payment_id=payment_id,
            paid_amount_minor=expected_amount_minor,
            paid_currency="PKR",
            occurred_at=now,
        )
        trigger_result = {
            "action": "paid_silent",
            "sale_reference": clean_ref,
            "http_status": 200,
            "response_json": json.dumps(
                {
                    "simulated_provider_status": "paid",
                    "provider_payment_id": payment_id,
                    "webhook_delivered": False,
                    "note": (
                        "Webhook intentionally dropped. Use 'Check Status With Provider' "
                        "on the cashier screen to recover."
                    ),
                }
            ),
            "ok": True,
        }
        return _render_simulator_page(
            request,
            db,
            user_session,
            selected_ref=clean_ref,
            trigger_result=trigger_result,
        )

    if clean_action == "pending":
        payload = {
            "event_id": event_id,
            "event_type": "payment.pending",
            "status": "pending",
            "sale_reference": clean_ref,
            "amount_minor": expected_amount_minor,
            "currency": "PKR",
            "occurred_at": now.isoformat(),
        }
    elif clean_action == "failed":
        record_simulated_provider_outcome(db, sale_reference=clean_ref, status="failed")
        payload = {
            "event_id": event_id,
            "event_type": "payment.failed",
            "status": "failed",
            "sale_reference": clean_ref,
            "amount_minor": expected_amount_minor,
            "currency": "PKR",
            "occurred_at": now.isoformat(),
        }
    elif clean_action == "expired":
        record_simulated_provider_outcome(db, sale_reference=clean_ref, status="expired")
        payload = {
            "event_id": event_id,
            "event_type": "payment.expired",
            "status": "expired",
            "sale_reference": clean_ref,
            "amount_minor": expected_amount_minor,
            "currency": "PKR",
            "occurred_at": now.isoformat(),
        }
    elif clean_action == "amount_mismatch":
        wrong_amount = (
            max(100, expected_amount_minor - 50000)
            if expected_amount_minor > 50000
            else expected_amount_minor + 50000
        )
        record_simulated_provider_outcome(
            db,
            sale_reference=clean_ref,
            status="paid",
            provider_payment_id=payment_id,
            paid_amount_minor=wrong_amount,
            paid_currency="PKR",
            occurred_at=now,
        )
        payload = {
            "event_id": event_id,
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": payment_id,
            "sale_reference": clean_ref,
            "amount_minor": wrong_amount,
            "currency": "PKR",
            "occurred_at": now.isoformat(),
        }
    elif clean_action == "invalid_signature":
        payload = {
            "event_id": event_id,
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": payment_id,
            "sale_reference": clean_ref,
            "amount_minor": expected_amount_minor,
            "currency": "PKR",
            "occurred_at": now.isoformat(),
        }
    else:
        record_simulated_provider_outcome(
            db,
            sale_reference=clean_ref,
            status="paid",
            provider_payment_id=payment_id,
            paid_amount_minor=expected_amount_minor,
            paid_currency="PKR",
            occurred_at=now,
        )
        payload = {
            "event_id": event_id,
            "event_type": "payment.paid",
            "status": "paid",
            "provider_payment_id": payment_id,
            "sale_reference": clean_ref,
            "amount_minor": expected_amount_minor,
            "currency": "PKR",
            "occurred_at": now.isoformat(),
        }

    raw_body = json.dumps(payload).encode("utf-8")
    headers = sign_mock_webhook(
        raw_body,
        secret=settings.mock_webhook_secret,
        event_id=event_id,
    )
    headers["Content-Type"] = "application/json"
    if clean_action == "invalid_signature":
        headers[MOCK_HEADER_SIGNATURE] = "sha256=tampered_signature_000000"

    transport = httpx.ASGITransport(app=request.app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://beacon.internal"
    ) as async_client:
        webhook_resp = await async_client.post(
            "/webhooks/mock", content=raw_body, headers=headers
        )

    db.expire_all()
    trigger_result = {
        "action": clean_action,
        "sale_reference": clean_ref,
        "http_status": webhook_resp.status_code,
        "response_json": webhook_resp.text,
        "ok": 200 <= webhook_resp.status_code < 300,
    }
    return _render_simulator_page(
        request,
        db,
        user_session,
        selected_ref=clean_ref,
        trigger_result=trigger_result,
    )
