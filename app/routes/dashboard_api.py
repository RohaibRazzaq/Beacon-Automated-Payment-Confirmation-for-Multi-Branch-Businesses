"""Head-office JSON API routes for filtered dashboard summary and transactions."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.db.models.user import User, UserRole, UserSession
from app.db.session import get_db
from app.services.auth_service import get_optional_session
from app.services.dashboard_service import (
    DashboardFilterError,
    get_dashboard_summary,
    list_branch_breakdown,
    list_dashboard_transactions,
    parse_dashboard_filters,
)
from app.services.reconciliation_worker import run_merchant_reconciliation_sweep

router = APIRouter(prefix="/dashboard", tags=["dashboard-api"])


def _require_admin_api(user_session: UserSession | None) -> User:
    if user_session is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    if user_session.user.role != UserRole.ADMIN.value:
        raise HTTPException(
            status_code=403, detail="Head-office administrator access required."
        )
    return user_session.user


@router.get("/summary")
def dashboard_summary_api(
    branch_id: str | None = None,
    cashier_id: str | None = None,
    date: str | None = None,
    status: str | None = None,
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Return filtered KPI summary totals and per-branch breakdown."""
    user = _require_admin_api(user_session)
    merchant = user.merchant

    try:
        filters = parse_dashboard_filters(
            branch_id=branch_id,
            cashier_id=cashier_id,
            date_str=date,
            status=status,
        )
        summary = get_dashboard_summary(
            db, merchant_id=merchant.id, filters=filters, sweep=True
        )
        by_branch = list_branch_breakdown(
            db, merchant_id=merchant.id, filters=filters, sweep=False
        )
    except DashboardFilterError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    return {
        "merchant_id": str(merchant.id),
        "merchant_name": merchant.name,
        "provider_mode": merchant.provider_mode,
        "filters": filters.to_dict(),
        "summary": summary.to_dict(),
        "by_branch": [row.to_dict() for row in by_branch],
    }


@router.get("/transactions")
def dashboard_transactions_api(
    branch_id: str | None = None,
    cashier_id: str | None = None,
    date: str | None = None,
    status: str | None = None,
    limit: int = Query(default=100, ge=1, le=250),
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Return filtered transaction history across authorized merchant branches."""
    user = _require_admin_api(user_session)
    merchant = user.merchant

    try:
        filters = parse_dashboard_filters(
            branch_id=branch_id,
            cashier_id=cashier_id,
            date_str=date,
            status=status,
        )
        transactions = list_dashboard_transactions(
            db, merchant_id=merchant.id, filters=filters, limit=limit, sweep=True
        )
    except DashboardFilterError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    return {
        "merchant_id": str(merchant.id),
        "filters": filters.to_dict(),
        "count": len(transactions),
        "transactions": transactions,
    }


@router.post("/reconcile-outstanding")
def dashboard_reconcile_outstanding_api(
    user_session: UserSession | None = Depends(get_optional_session),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Run a bounded reconciliation sweep across outstanding merchant sales."""
    user = _require_admin_api(user_session)
    result = run_merchant_reconciliation_sweep(db, merchant_id=user.merchant_id)
    return {
        "merchant_id": str(user.merchant_id),
        "merchant_name": user.merchant.name,
        "provider_mode": user.merchant.provider_mode,
        "sweep": result.to_dict(),
    }
