"""Branch-locked cashier workspace, sale creation, QR display, and SSE stream."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
import json
import uuid

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.qr import render_qr_svg_inline
from app.core.security import generate_csrf_token, verify_csrf_token
from app.core.time import format_pkt, utc_now
from app.db.models.merchant import ProviderMode
from app.db.models.sale import SaleStatus
from app.db.models.user import UserRole, UserSession
from app.db.session import get_db
from app.services.auth_service import get_optional_session
from app.services.event_stream import sale_event_broker, serialize_sale_state
from app.services.reconciliation_service import reconcile_sale_with_provider
from app.services.reconciliation_worker import reconcile_ambiguous_creation
from app.services.sale_service import (
    SaleIdempotencyConflictError,
    SaleNotFoundError,
    SaleValidationError,
    create_branch_sale,
    get_sale_for_user,
    list_branch_sales,
    parse_pkr_to_minor,
    refresh_sale_expiry_if_needed,
)

router = APIRouter(prefix="/cashier", tags=["cashier"])


@contextmanager
def _short_db_session(request: Request) -> Iterator[Session]:
    """Open a short-lived DB session respecting FastAPI dependency_overrides."""
    provider = request.app.dependency_overrides.get(get_db, get_db)
    gen = provider()
    db = next(gen)
    try:
        yield db
    finally:
        try:
            next(gen)
        except StopIteration:
            pass


def _is_simulator_available(merchant_provider_key: str, merchant_mode: str) -> bool:
    settings = get_settings()
    return (
        settings.app_env.strip().lower() != "production"
        and merchant_provider_key == "mock"
        and merchant_mode == ProviderMode.SIMULATED.value
    )


def _forbidden_non_cashier(request: Request, user_session: UserSession) -> HTMLResponse:
    user = user_session.user
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="errors/forbidden.html",
        context={
            "page_title": "Access Denied — Beacon",
            "message": (
                "The cashier counter view requires a branch cashier account. "
                "Please use the Head Office dashboard."
            ),
            "home_url": "/admin",
            "user": user,
            "merchant": user.merchant,
        },
        status_code=403,
    )


def _render_cashier_home(
    request: Request,
    db: Session,
    user_session: UserSession,
    *,
    status_code: int = 200,
    error: str | None = None,
    amount_value: str = "",
    idempotency_key: str | None = None,
) -> HTMLResponse:
    settings = get_settings()
    user = user_session.user
    merchant = user.merchant
    branch = user.branch
    csrf_token = generate_csrf_token(user_session.token_hash, settings.session_secret)
    recent_sales = list_branch_sales(
        db, merchant_id=user.merchant_id, branch_id=user.branch_id
    )
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="cashier/home.html",
        context={
            "page_title": f"{branch.name} Counter — Beacon",
            "user": user,
            "merchant": merchant,
            "branch": branch,
            "csrf_token": csrf_token,
            "idempotency_key": idempotency_key or str(uuid.uuid4()),
            "amount_value": amount_value,
            "error": error,
            "recent_sales": [serialize_sale_state(s) for s in recent_sales],
            "current_pkt_time": format_pkt(utc_now()),
            "show_simulator_link": _is_simulator_available(
                merchant.provider_key, merchant.provider_mode
            ),
        },
        status_code=status_code,
    )


@router.get("", response_model=None)
@router.get("/", response_model=None)
def cashier_home(
    request: Request,
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    """Render the branch-bound cashier home view with new sale form."""
    if user_session is None:
        return RedirectResponse(url="/login", status_code=303)
    if user_session.user.role != UserRole.CASHIER.value:
        return _forbidden_non_cashier(request, user_session)
    return _render_cashier_home(request, db, user_session)


@router.post("/sales", response_model=None)
def create_sale_submit(
    request: Request,
    amount_pkr: str = Form(default=""),
    idempotency_key: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    """Create a PKR sale idempotently for the cashier's bound branch."""
    if user_session is None:
        return RedirectResponse(url="/login", status_code=303)
    if user_session.user.role != UserRole.CASHIER.value:
        return _forbidden_non_cashier(request, user_session)

    settings = get_settings()
    if not verify_csrf_token(
        user_session.token_hash, settings.session_secret, csrf_token
    ):
        return request.app.state.templates.TemplateResponse(
            request=request,
            name="errors/forbidden.html",
            context={
                "page_title": "Forbidden — Beacon",
                "message": "Invalid or missing security token. Please refresh and try again.",
                "home_url": "/cashier",
                "user": user_session.user,
                "merchant": user_session.user.merchant,
            },
            status_code=403,
        )

    try:
        amount_minor = parse_pkr_to_minor(amount_pkr)
        sale, _ = create_branch_sale(
            db,
            user=user_session.user,
            amount_minor=amount_minor,
            idempotency_key=idempotency_key or str(uuid.uuid4()),
            settings=settings,
        )
    except SaleValidationError as exc:
        return _render_cashier_home(
            request,
            db,
            user_session,
            status_code=400,
            error=str(exc),
            amount_value=amount_pkr.strip(),
            idempotency_key=idempotency_key.strip() or str(uuid.uuid4()),
        )
    except SaleIdempotencyConflictError as exc:
        return _render_cashier_home(
            request,
            db,
            user_session,
            status_code=409,
            error=str(exc),
            amount_value=amount_pkr.strip(),
            idempotency_key=str(uuid.uuid4()),
        )

    return RedirectResponse(url=f"/cashier/sales/{sale.id}", status_code=303)


def _render_sale_detail_page(
    request: Request,
    user_session: UserSession,
    sale,
    *,
    reconciliation_report: dict[str, object] | None = None,
) -> HTMLResponse:
    settings = get_settings()
    csrf_token = generate_csrf_token(user_session.token_hash, settings.session_secret)
    qr_svg = (
        render_qr_svg_inline(sale.qr_payload)
        if sale.qr_payload and sale.status == SaleStatus.PENDING.value
        else None
    )
    sale_data = serialize_sale_state(sale)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="cashier/sale_detail.html",
        context={
            "page_title": f"{sale.reference} — Beacon",
            "user": user_session.user,
            "merchant": user_session.user.merchant,
            "branch": user_session.user.branch,
            "csrf_token": csrf_token,
            "sale": sale_data,
            "qr_svg": qr_svg,
            "reconciliation_report": reconciliation_report,
            "show_simulator_link": _is_simulator_available(
                user_session.user.merchant.provider_key,
                user_session.user.merchant.provider_mode,
            ),
        },
    )


@router.get("/sales/{sale_id}", response_model=None)
def sale_detail_page(
    request: Request,
    sale_id: uuid.UUID,
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    """Render the live QR and payment status screen for a branch sale."""
    if user_session is None:
        return RedirectResponse(url="/login", status_code=303)
    if user_session.user.role != UserRole.CASHIER.value:
        return _forbidden_non_cashier(request, user_session)

    try:
        sale = get_sale_for_user(db, user=user_session.user, sale_id=sale_id)
    except SaleNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError:
        return request.app.state.templates.TemplateResponse(
            request=request,
            name="errors/forbidden.html",
            context={
                "page_title": "Access Denied — Beacon",
                "message": "This sale belongs to another branch and cannot be viewed from your counter.",
                "home_url": "/cashier",
                "user": user_session.user,
                "merchant": user_session.user.merchant,
            },
            status_code=403,
        )

    return _render_sale_detail_page(request, user_session, sale)


@router.post("/sales/{sale_id}/reconcile", response_model=None)
def reconcile_sale_submit(
    request: Request,
    sale_id: uuid.UUID,
    csrf_token: str = Form(default=""),
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    """Trigger on-demand provider status lookup and comparison from the counter."""
    if user_session is None:
        return RedirectResponse(url="/login", status_code=303)
    if user_session.user.role != UserRole.CASHIER.value:
        return _forbidden_non_cashier(request, user_session)

    settings = get_settings()
    if not verify_csrf_token(
        user_session.token_hash, settings.session_secret, csrf_token
    ):
        return request.app.state.templates.TemplateResponse(
            request=request,
            name="errors/forbidden.html",
            context={
                "page_title": "Forbidden — Beacon",
                "message": "Invalid or missing security token. Please refresh and try again.",
                "home_url": f"/cashier/sales/{sale_id}",
                "user": user_session.user,
                "merchant": user_session.user.merchant,
            },
            status_code=403,
        )

    try:
        sale = get_sale_for_user(db, user=user_session.user, sale_id=sale_id)
    except SaleNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError:
        return request.app.state.templates.TemplateResponse(
            request=request,
            name="errors/forbidden.html",
            context={
                "page_title": "Access Denied — Beacon",
                "message": "This sale belongs to another branch and cannot be checked from your counter.",
                "home_url": "/cashier",
                "user": user_session.user,
                "merchant": user_session.user.merchant,
            },
            status_code=403,
        )

    if sale.provider_qr_id is None and sale.status in (
        SaleStatus.CREATING.value,
        SaleStatus.REVIEW_REQUIRED.value,
    ):
        reconcile_ambiguous_creation(db, sale_id=sale_id)

    report = reconcile_sale_with_provider(db, sale_id=sale_id, apply_recovery=True)
    updated_sale = get_sale_for_user(db, user=user_session.user, sale_id=sale_id)
    return _render_sale_detail_page(
        request,
        user_session,
        updated_sale,
        reconciliation_report=report.to_dict(),
    )


@router.get("/sales/{sale_id}/stream")
async def sale_status_stream(
    request: Request,
    sale_id: uuid.UUID,
) -> StreamingResponse:
    """Stream live Server-Sent Events for an authorized cashier's sale."""
    handle = sale_event_broker.subscribe(sale_id)
    try:
        with _short_db_session(request) as db:
            user_session = get_optional_session(request, db)
            if user_session is None:
                raise HTTPException(status_code=401, detail="Authentication required.")
            if user_session.user.role != UserRole.CASHIER.value:
                raise HTTPException(status_code=403, detail="Cashier access required.")
            try:
                sale = get_sale_for_user(db, user=user_session.user, sale_id=sale_id)
            except SaleNotFoundError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            initial_payload = serialize_sale_state(sale)
    except Exception:
        sale_event_broker.unsubscribe(sale_id, handle)
        raise

    async def event_generator():
        _, queue = handle
        last_status = initial_payload["status"]
        elapsed_since_heartbeat = 0
        try:
            yield f"event: status\ndata: {json.dumps(initial_payload)}\n\n"
            if initial_payload["is_terminal"]:
                return

            while True:
                if await request.is_disconnected():
                    break
                try:
                    update = await asyncio.wait_for(queue.get(), timeout=1.0)
                    elapsed_since_heartbeat = 0
                    last_status = update.get("status", last_status)
                    yield f"event: status\ndata: {json.dumps(update)}\n\n"
                    if update.get("is_terminal"):
                        break
                except asyncio.TimeoutError:
                    elapsed_since_heartbeat += 1
                    if elapsed_since_heartbeat < 15:
                        continue
                    elapsed_since_heartbeat = 0
                    with _short_db_session(request) as poll_db:
                        refreshed = refresh_sale_expiry_if_needed(poll_db, sale_id)
                        if (
                            refreshed is not None
                            and refreshed.status != last_status
                        ):
                            payload = serialize_sale_state(refreshed)
                            last_status = payload["status"]
                            yield f"event: status\ndata: {json.dumps(payload)}\n\n"
                            if payload.get("is_terminal"):
                                break
                    yield ": heartbeat\n\n"
        finally:
            sale_event_broker.unsubscribe(sale_id, handle)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
