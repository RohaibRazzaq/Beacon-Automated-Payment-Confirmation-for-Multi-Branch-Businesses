"""Head-office administrator dashboard, transaction filters, and branch management routes."""

import uuid

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import generate_csrf_token, verify_csrf_token
from app.core.time import format_pkt, to_pkt, utc_now
from app.db.models.merchant import ProviderMode
from app.db.models.sale import SaleStatus
from app.db.models.user import UserRole, UserSession
from app.db.session import get_db
from app.services.auth_service import get_optional_session
from app.services.branch_service import (
    BranchConflictError,
    BranchValidationError,
    create_branch,
    list_branches,
)
from app.services.dashboard_service import (
    DashboardFilterError,
    DashboardFilters,
    get_dashboard_summary,
    list_branch_breakdown,
    list_dashboard_transactions,
    list_merchant_cashiers,
    parse_dashboard_filters,
    validate_merchant_filter_ownership,
)
from app.services.reconciliation_service import reconcile_sale_with_provider
from app.services.reconciliation_worker import (
    reconcile_ambiguous_creation,
    run_merchant_reconciliation_sweep,
)
from app.services.sale_service import SaleNotFoundError, get_sale_for_user

router = APIRouter(prefix="/admin", tags=["admin"])


def _is_simulator_available(provider_key: str, provider_mode: str) -> bool:
    settings = get_settings()
    return (
        settings.app_env.strip().lower() != "production"
        and provider_key == "mock"
        and provider_mode == ProviderMode.SIMULATED.value
    )


def _render_admin_dashboard(
    request: Request,
    db: Session,
    user_session: UserSession,
    *,
    status_code: int = 200,
    error: str | None = None,
    success: str | None = None,
    form_values: dict[str, str] | None = None,
    filters: DashboardFilters | None = None,
    filter_error: str | None = None,
    reconciliation_notice: dict[str, object] | None = None,
    sweep_notice: dict[str, object] | None = None,
) -> HTMLResponse:
    settings = get_settings()
    user = user_session.user
    merchant = user.merchant
    active_filters = filters or DashboardFilters()
    branches = list_branches(db, merchant.id)
    cashiers = list_merchant_cashiers(db, merchant.id)
    summary = get_dashboard_summary(
        db, merchant_id=merchant.id, filters=active_filters, sweep=True
    )
    branch_breakdown = list_branch_breakdown(
        db, merchant_id=merchant.id, filters=active_filters, sweep=False
    )
    transactions = list_dashboard_transactions(
        db, merchant_id=merchant.id, filters=active_filters, limit=100, sweep=False
    )
    csrf_token = generate_csrf_token(user_session.token_hash, settings.session_secret)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin/dashboard.html",
        context={
            "page_title": f"{merchant.name} Head Office — Beacon",
            "user": user,
            "merchant": merchant,
            "branches": branches,
            "cashiers": cashiers,
            "branch_count": len(branches),
            "summary": summary.to_dict(),
            "branch_breakdown": [row.to_dict() for row in branch_breakdown],
            "transactions": transactions,
            "filters": active_filters.to_dict(),
            "has_active_filters": active_filters.has_any(),
            "filter_error": filter_error,
            "status_options": [s.value for s in SaleStatus],
            "today_pkt": to_pkt(utc_now()).date().isoformat(),
            "reconciliation_notice": reconciliation_notice,
            "sweep_notice": sweep_notice,
            "csrf_token": csrf_token,
            "error": error,
            "success": success,
            "form_values": form_values or {"code": "", "name": "", "city": ""},
            "current_pkt_time": format_pkt(utc_now()),
            "payfast_pk_configured": settings.payfast_pk_configured(),
            "show_simulator_link": _is_simulator_available(
                merchant.provider_key, merchant.provider_mode
            ),
        },
        status_code=status_code,
    )


def _forbidden_non_admin(request: Request, user_session: UserSession) -> HTMLResponse:
    user = user_session.user
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="errors/forbidden.html",
        context={
            "page_title": "Access Denied — Beacon",
            "message": (
                "Head Office dashboard and branch management are restricted to "
                "merchant administrators."
            ),
            "home_url": "/cashier",
            "user": user,
            "merchant": user.merchant,
        },
        status_code=403,
    )


def _forbidden_admin_resource(
    request: Request, user_session: UserSession, message: str
) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="errors/forbidden.html",
        context={
            "page_title": "Access Denied — Beacon",
            "message": message,
            "home_url": "/admin",
            "user": user_session.user,
            "merchant": user_session.user.merchant,
        },
        status_code=403,
    )


@router.get("", response_model=None)
@router.get("/", response_model=None)
def admin_dashboard(
    request: Request,
    branch_id: str | None = None,
    cashier_id: str | None = None,
    date: str | None = None,
    status: str | None = None,
    branch_created: int | None = None,
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    """Render the Head Office dashboard with filtered KPI totals and history."""
    if user_session is None:
        return RedirectResponse(url="/login", status_code=303)
    if user_session.user.role != UserRole.ADMIN.value:
        return _forbidden_non_admin(request, user_session)

    success_msg = (
        "New branch created and ready for sales." if branch_created == 1 else None
    )
    try:
        filters = parse_dashboard_filters(
            branch_id=branch_id,
            cashier_id=cashier_id,
            date_str=date,
            status=status,
        )
        validate_merchant_filter_ownership(
            db, merchant_id=user_session.user.merchant_id, filters=filters
        )
    except DashboardFilterError as exc:
        return _render_admin_dashboard(
            request,
            db,
            user_session,
            status_code=400,
            filter_error=str(exc),
            success=success_msg,
        )
    except PermissionError as exc:
        return _forbidden_admin_resource(request, user_session, str(exc))

    return _render_admin_dashboard(
        request,
        db,
        user_session,
        success=success_msg,
        filters=filters,
    )


@router.post("/branches", response_model=None)
def create_branch_submit(
    request: Request,
    code: str = Form(default=""),
    name: str = Form(default=""),
    city: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    """Create a new branch under the authenticated admin's merchant."""
    if user_session is None:
        return RedirectResponse(url="/login", status_code=303)
    if user_session.user.role != UserRole.ADMIN.value:
        return _forbidden_non_admin(request, user_session)

    settings = get_settings()
    if not verify_csrf_token(
        user_session.token_hash, settings.session_secret, csrf_token
    ):
        return _forbidden_admin_resource(
            request,
            user_session,
            "Invalid or missing security token. Please refresh and try again.",
        )

    preserved = {"code": code.strip(), "name": name.strip(), "city": city.strip()}
    try:
        create_branch(
            db,
            merchant_id=user_session.user.merchant_id,
            code=code,
            name=name,
            city=city,
        )
    except BranchValidationError as exc:
        return _render_admin_dashboard(
            request,
            db,
            user_session,
            status_code=400,
            error=str(exc),
            form_values=preserved,
        )
    except BranchConflictError as exc:
        return _render_admin_dashboard(
            request,
            db,
            user_session,
            status_code=409,
            error=str(exc),
            form_values=preserved,
        )

    return RedirectResponse(url="/admin?branch_created=1", status_code=303)


@router.post("/sales/{sale_id}/reconcile", response_model=None)
def admin_reconcile_sale_submit(
    request: Request,
    sale_id: uuid.UUID,
    csrf_token: str = Form(default=""),
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    """Run provider status reconciliation for an authorized merchant sale."""
    if user_session is None:
        return RedirectResponse(url="/login", status_code=303)
    if user_session.user.role != UserRole.ADMIN.value:
        return _forbidden_non_admin(request, user_session)

    settings = get_settings()
    if not verify_csrf_token(
        user_session.token_hash, settings.session_secret, csrf_token
    ):
        return _forbidden_admin_resource(
            request,
            user_session,
            "Invalid or missing security token. Please refresh and try again.",
        )

    try:
        sale = get_sale_for_user(db, user=user_session.user, sale_id=sale_id)
    except SaleNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        return _forbidden_admin_resource(request, user_session, str(exc))

    if sale.provider_qr_id is None and sale.status in (
        SaleStatus.CREATING.value,
        SaleStatus.REVIEW_REQUIRED.value,
    ):
        reconcile_ambiguous_creation(db, sale_id=sale_id)

    report = reconcile_sale_with_provider(db, sale_id=sale_id, apply_recovery=True)
    return _render_admin_dashboard(
        request,
        db,
        user_session,
        reconciliation_notice=report.to_dict(),
    )


@router.post("/reconcile-sweep", response_model=None)
def admin_reconcile_sweep_submit(
    request: Request,
    csrf_token: str = Form(default=""),
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    """Run a bounded reconciliation sweep across outstanding merchant sales."""
    if user_session is None:
        return RedirectResponse(url="/login", status_code=303)
    if user_session.user.role != UserRole.ADMIN.value:
        return _forbidden_non_admin(request, user_session)

    settings = get_settings()
    if not verify_csrf_token(
        user_session.token_hash, settings.session_secret, csrf_token
    ):
        return _forbidden_admin_resource(
            request,
            user_session,
            "Invalid or missing security token. Please refresh and try again.",
        )

    sweep_result = run_merchant_reconciliation_sweep(
        db, merchant_id=user_session.user.merchant_id
    )
    return _render_admin_dashboard(
        request,
        db,
        user_session,
        sweep_notice=sweep_result.to_dict(),
    )
