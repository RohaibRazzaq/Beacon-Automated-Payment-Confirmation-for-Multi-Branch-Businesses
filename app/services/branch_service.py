"""Branch management services supporting arbitrary branches per merchant."""

import re
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models.branch import Branch

_BRANCH_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,31}$")


class BranchValidationError(ValueError):
    """Raised when branch input fields fail validation."""


class BranchConflictError(ValueError):
    """Raised when creating a branch whose code already exists for the merchant."""


def list_branches(db: Session, merchant_id: uuid.UUID) -> list[Branch]:
    """Return all branches for a merchant ordered by creation time and code."""
    stmt = (
        select(Branch)
        .where(Branch.merchant_id == merchant_id)
        .order_by(Branch.created_at.asc(), Branch.code.asc())
    )
    return list(db.scalars(stmt).all())


def create_branch(
    db: Session,
    merchant_id: uuid.UUID,
    code: str,
    name: str,
    city: str,
) -> Branch:
    """Create a new branch under a merchant with no artificial branch-count limit."""
    clean_code = code.strip().upper()
    clean_name = name.strip()
    clean_city = city.strip()

    if not clean_code or not _BRANCH_CODE_RE.match(clean_code):
        raise BranchValidationError(
            "Branch code is required (1–32 letters, numbers, '-' or '_', e.g., BR-03)."
        )
    if not clean_name or len(clean_name) > 120:
        raise BranchValidationError(
            "Branch name is required and must be 120 characters or fewer."
        )
    if not clean_city or len(clean_city) > 80:
        raise BranchValidationError(
            "City is required and must be 80 characters or fewer."
        )

    existing = db.scalars(
        select(Branch).where(
            Branch.merchant_id == merchant_id,
            Branch.code == clean_code,
        )
    ).first()
    if existing is not None:
        raise BranchConflictError(
            f"Branch code '{clean_code}' already exists for this business."
        )

    branch = Branch(
        merchant_id=merchant_id,
        code=clean_code,
        name=clean_name,
        city=clean_city,
        is_active=True,
    )
    db.add(branch)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BranchConflictError(
            f"Branch code '{clean_code}' already exists for this business."
        ) from exc
    db.refresh(branch)
    return branch
