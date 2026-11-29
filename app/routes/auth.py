"""Authentication routes: root redirect, login, and CSRF-protected logout."""

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import verify_csrf_token
from app.db.models.user import UserRole, UserSession
from app.db.session import get_db
from app.services.auth_service import (
    SESSION_COOKIE_NAME,
    authenticate_user,
    create_session,
    get_optional_session,
    revoke_session,
)

router = APIRouter(tags=["auth"])


def _home_path_for_role(role: str) -> str:
    return "/admin" if role == UserRole.ADMIN.value else "/cashier"


@router.get("/")
def root_redirect(
    user_session: UserSession | None = Depends(get_optional_session),
) -> RedirectResponse:
    """Route authenticated users to their role home and guests to /login."""
    if user_session is None:
        return RedirectResponse(url="/login", status_code=303)
    return RedirectResponse(
        url=_home_path_for_role(user_session.user.role), status_code=303
    )


@router.get("/login", response_model=None)
def login_page(
    request: Request,
    logged_out: int | None = None,
    user_session: UserSession | None = Depends(get_optional_session),
) -> HTMLResponse | RedirectResponse:
    """Render the login screen or redirect an active session to its workspace."""
    if user_session is not None:
        return RedirectResponse(
            url=_home_path_for_role(user_session.user.role), status_code=303
        )
    settings = get_settings()
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="auth/login.html",
        context={
            "page_title": "Sign In — Beacon",
            "error": None,
            "notice": "You have been signed out." if logged_out == 1 else None,
            "username_value": "",
            "show_demo_hint": settings.app_env == "development",
        },
    )


@router.post("/login", response_model=None)
def login_submit(
    request: Request,
    username: str = Form(default=""),
    password: str = Form(default=""),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    """Authenticate credentials and issue an HttpOnly server-side session cookie."""
    settings = get_settings()
    user = authenticate_user(db, username=username, password=password)
    if user is None:
        return request.app.state.templates.TemplateResponse(
            request=request,
            name="auth/login.html",
            context={
                "page_title": "Sign In — Beacon",
                "error": "Invalid username or password.",
                "notice": None,
                "username_value": username.strip(),
                "show_demo_hint": settings.app_env == "development",
            },
            status_code=401,
        )

    _, raw_token = create_session(db, user=user, ttl_hours=settings.session_ttl_hours)
    response = RedirectResponse(
        url=_home_path_for_role(user.role),
        status_code=303,
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=settings.session_ttl_hours * 3600,
        path="/",
    )
    return response


@router.post("/logout", response_model=None)
def logout_submit(
    request: Request,
    csrf_token: str = Form(default=""),
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    """Revoke the active session after validating the per-session CSRF token."""
    if user_session is None:
        return RedirectResponse(url="/login", status_code=303)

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
                "home_url": _home_path_for_role(user_session.user.role),
                "user": user_session.user,
                "merchant": user_session.user.merchant,
            },
            status_code=403,
        )

    revoke_session(db, user_session)
    response = RedirectResponse(url="/login?logged_out=1", status_code=303)
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return response
