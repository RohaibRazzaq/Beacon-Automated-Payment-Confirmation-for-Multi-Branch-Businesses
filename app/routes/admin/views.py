"""Head-office administrator dashboard and branch management routes."""

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import generate_csrf_token, verify_csrf_token
from app.core.time import format_pkt, utc_now
from app.db.models.user import UserRole, UserSession
from app.db.session import get_db
from app.services.auth_service import get_optional_session
from app.services.branch_service import (
    BranchConflictError,
    BranchValidationError,
    create_branch,
    list_branches,
)

router = APIRouter(prefix="/admin", tags=["admin"])


def _render_admin_dashboard(
    request: Request,
    db: Session,
    user_session: UserSession,
    *,
    status_code: int = 200,
    error: str | None = None,
    success: str | None = None,
    form_values: dict[str, str] | None = None,
) -> HTMLResponse:
    settings = get_settings()
    user = user_session.user
    merchant = user.merchant
    branches = list_branches(db, merchant.id)
    csrf_token = generate_csrf_token(user_session.token_hash, settings.session_secret)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin/dashboard.html",
        context={
            "page_title": f"{merchant.name} Head Office — Beacon",
            "user": user,
            "merchant": merchant,
            "branches": branches,
            "branch_count": len(branches),
            "csrf_token": csrf_token,
            "error": error,
            "success": success,
            "form_values": form_values or {"code": "", "name": "", "city": ""},
            "current_pkt_time": format_pkt(utc_now()),
            "payfast_pk_configured": settings.payfast_pk_configured(),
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


@router.get("", response_model=None)
@router.get("/", response_model=None)
def admin_dashboard(
    request: Request,
    branch_created: int | None = None,
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    """Render the Head Office dashboard with arbitrary branch creation support."""
    if user_session is None:
        return RedirectResponse(url="/login", status_code=303)
    if user_session.user.role != UserRole.ADMIN.value:
        return _forbidden_non_admin(request, user_session)

    success_msg = "New branch created and ready for sales." if branch_created == 1 else None
    return _render_admin_dashboard(request, db, user_session, success=success_msg)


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
        return request.app.state.templates.TemplateResponse(
            request=request,
            name="errors/forbidden.html",
            context={
                "page_title": "Forbidden — Beacon",
                "message": "Invalid or missing security token. Please refresh and try again.",
                "home_url": "/admin",
                "user": user_session.user,
                "merchant": user_session.user.merchant,
            },
            status_code=403,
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
