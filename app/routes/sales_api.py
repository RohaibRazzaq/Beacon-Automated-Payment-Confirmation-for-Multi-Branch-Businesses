"""JSON API routes for idempotent sale creation and authorized sale lookup."""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models.sale import SaleStatus
from app.db.models.user import UserRole, UserSession
from app.db.session import get_db
from app.services.auth_service import get_optional_session
from app.services.event_stream import serialize_sale_state
from app.services.reconciliation_service import reconcile_sale_with_provider
from app.services.reconciliation_worker import reconcile_ambiguous_creation
from app.services.sale_service import (
    SaleIdempotencyConflictError,
    SaleNotFoundError,
    SaleValidationError,
    create_branch_sale,
    get_sale_for_user,
)

router = APIRouter(prefix="/api/sales", tags=["sales-api"])


class CreateSaleRequest(BaseModel):
    """Request body for JSON sale creation."""

    amount_minor: int = Field(gt=0)
    idempotency_key: str = Field(min_length=1, max_length=128)


@router.post("")
@router.post("/")
def api_create_sale(
    payload: CreateSaleRequest,
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Create a branch sale idempotently and return normalized sale JSON."""
    if user_session is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if user_session.user.role != UserRole.CASHIER.value:
        raise HTTPException(status_code=403, detail="Cashier access required.")

    settings = get_settings()
    try:
        sale, created_new = create_branch_sale(
            db,
            user=user_session.user,
            amount_minor=payload.amount_minor,
            idempotency_key=payload.idempotency_key,
            settings=settings,
        )
    except SaleValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SaleIdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return JSONResponse(
        status_code=201 if created_new else 200,
        content=serialize_sale_state(sale),
    )


@router.get("/{sale_id}")
def api_get_sale(
    sale_id: uuid.UUID,
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Return authoritative current sale status with branch/merchant enforcement."""
    if user_session is None:
        raise HTTPException(status_code=401, detail="Authentication required.")

    try:
        sale = get_sale_for_user(db, user=user_session.user, sale_id=sale_id)
    except SaleNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    return serialize_sale_state(sale)


@router.post("/{sale_id}/reconcile")
def api_reconcile_sale(
    sale_id: uuid.UUID,
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Query the provider status API, recover missing callbacks, and compare fields."""
    if user_session is None:
        raise HTTPException(status_code=401, detail="Authentication required.")

    try:
        sale = get_sale_for_user(db, user=user_session.user, sale_id=sale_id)
    except SaleNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    if sale.provider_qr_id is None and sale.status in (
        SaleStatus.CREATING.value,
        SaleStatus.REVIEW_REQUIRED.value,
    ):
        reconcile_ambiguous_creation(db, sale_id=sale_id)

    report = reconcile_sale_with_provider(db, sale_id=sale_id, apply_recovery=True)
    return report.to_dict()
