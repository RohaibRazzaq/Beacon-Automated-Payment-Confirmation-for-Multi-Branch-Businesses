"""Authentication, DB-backed session management, and branch access enforcement."""

from datetime import timedelta
import uuid

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.security import (
    generate_session_token,
    hash_password,
    hash_session_token,
    verify_password,
)
from app.core.time import utc_now
from app.db.models.user import User, UserRole, UserSession
from app.db.session import get_db

SESSION_COOKIE_NAME = "beacon_session"
_DUMMY_PASSWORD_HASH = hash_password("beacon-constant-time-guard")


def authenticate_user(db: Session, username: str, password: str) -> User | None:
    """Authenticate an active user belonging to an active merchant."""
    clean_username = username.strip()
    if not clean_username or not password:
        verify_password("placeholder", _DUMMY_PASSWORD_HASH)
        return None

    stmt = (
        select(User)
        .options(joinedload(User.merchant), joinedload(User.branch))
        .where(User.username == clean_username)
    )
    user = db.scalars(stmt).first()
    if user is None:
        verify_password(password, _DUMMY_PASSWORD_HASH)
        return None

    if not verify_password(password, user.password_hash):
        return None
    if not user.is_active or user.merchant is None or not user.merchant.is_active:
        return None
    return user


def create_session(
    db: Session, user: User, ttl_hours: int
) -> tuple[UserSession, str]:
    """Create and persist a revocable server-side session for a user."""
    raw_token = generate_session_token()
    token_hash = hash_session_token(raw_token)
    now = utc_now()
    user_session = UserSession(
        user_id=user.id,
        token_hash=token_hash,
        created_at=now,
        expires_at=now + timedelta(hours=ttl_hours),
    )
    db.add(user_session)
    db.commit()
    db.refresh(user_session)
    return user_session, raw_token


def get_session_by_token(
    db: Session, raw_token: str | None
) -> UserSession | None:
    """Look up an active, non-expired, non-revoked session by raw cookie token."""
    if not raw_token:
        return None
    token_hash = hash_session_token(raw_token)
    stmt = (
        select(UserSession)
        .options(
            joinedload(UserSession.user).joinedload(User.merchant),
            joinedload(UserSession.user).joinedload(User.branch),
        )
        .where(UserSession.token_hash == token_hash)
    )
    user_session = db.scalars(stmt).first()
    if user_session is None:
        return None
    if user_session.revoked_at is not None:
        return None
    if user_session.expires_at <= utc_now():
        return None
    user = user_session.user
    if (
        user is None
        or not user.is_active
        or user.merchant is None
        or not user.merchant.is_active
    ):
        return None
    return user_session


def revoke_session(db: Session, user_session: UserSession) -> None:
    """Revoke a session immediately so its cookie cannot be replayed."""
    user_session.revoked_at = utc_now()
    db.add(user_session)
    db.commit()


def assert_branch_access(
    user: User, branch_id: uuid.UUID, branch_merchant_id: uuid.UUID
) -> None:
    """Enforce server-side merchant and branch boundaries."""
    if branch_merchant_id != user.merchant_id:
        raise PermissionError("Cross-merchant branch access denied.")
    if user.role == UserRole.CASHIER.value and user.branch_id != branch_id:
        raise PermissionError("Cashier cannot access another branch.")


def get_optional_session(
    request: Request, db: Session = Depends(get_db)
) -> UserSession | None:
    """FastAPI dependency returning the current authenticated UserSession or None."""
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    return get_session_by_token(db, raw_token)
