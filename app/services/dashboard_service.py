"""Head-office dashboard aggregation, PKT date filtering, and ownership checks."""

from dataclasses import asdict, dataclass
from datetime import date
import uuid

from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session, joinedload

from app.core.time import format_pkr_minor, pkt_date_bounds_utc, utc_now
from app.db.models.branch import Branch
from app.db.models.sale import Sale, SaleStatus
from app.db.models.user import User, UserRole
from app.services.event_stream import serialize_sale_state


class DashboardFilterError(ValueError):
    """Raised when dashboard query parameters are invalid."""


@dataclass(frozen=True)
class DashboardFilters:
    """Validated head-office dashboard filter parameters."""

    branch_id: uuid.UUID | None = None
    cashier_id: uuid.UUID | None = None
    date_pkt: date | None = None
    status: str | None = None

    def has_any(self) -> bool:
        return any(
            val is not None
            for val in (self.branch_id, self.cashier_id, self.date_pkt, self.status)
        )

    def to_dict(self) -> dict[str, str | None]:
        return {
            "branch_id": str(self.branch_id) if self.branch_id else None,
            "cashier_id": str(self.cashier_id) if self.cashier_id else None,
            "date": self.date_pkt.isoformat() if self.date_pkt else None,
            "status": self.status,
        }


@dataclass(frozen=True)
class DashboardSummary:
    """Aggregate KPI totals strictly matching active dashboard filters."""

    total_count: int
    paid_count: int
    paid_total_minor: int
    paid_total_formatted: str
    pending_count: int
    expired_count: int
    review_required_count: int
    creation_failed_count: int

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class BranchSummaryRow:
    """Per-branch filtered KPI breakdown row."""

    branch_id: str
    branch_code: str
    branch_name: str
    city: str
    total_count: int
    paid_count: int
    paid_total_minor: int
    paid_total_formatted: str
    pending_count: int
    expired_count: int
    review_required_count: int

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


_VALID_STATUSES = {status.value for status in SaleStatus}


def _clean_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def parse_dashboard_filters(
    *,
    branch_id: str | None = None,
    cashier_id: str | None = None,
    date_str: str | None = None,
    status: str | None = None,
) -> DashboardFilters:
    """Parse and validate branch, cashier, PKT date, and status filter inputs."""
    parsed_branch: uuid.UUID | None = None
    parsed_cashier: uuid.UUID | None = None
    parsed_date: date | None = None
    parsed_status: str | None = None

    raw_branch = _clean_optional_str(branch_id)
    if raw_branch is not None:
        try:
            parsed_branch = uuid.UUID(raw_branch)
        except ValueError as exc:
            raise DashboardFilterError("Invalid branch filter ID.") from exc

    raw_cashier = _clean_optional_str(cashier_id)
    if raw_cashier is not None:
        try:
            parsed_cashier = uuid.UUID(raw_cashier)
        except ValueError as exc:
            raise DashboardFilterError("Invalid cashier filter ID.") from exc

    raw_date = _clean_optional_str(date_str)
    if raw_date is not None:
        try:
            parsed_date = date.fromisoformat(raw_date)
        except ValueError as exc:
            raise DashboardFilterError(
                "Invalid date filter. Use YYYY-MM-DD (Asia/Karachi)."
            ) from exc

    raw_status = _clean_optional_str(status)
    if raw_status is not None:
        normalized_status = raw_status.lower()
        if normalized_status not in _VALID_STATUSES:
            raise DashboardFilterError(
                f"Unsupported status filter '{raw_status}'."
            )
        parsed_status = normalized_status

    return DashboardFilters(
        branch_id=parsed_branch,
        cashier_id=parsed_cashier,
        date_pkt=parsed_date,
        status=parsed_status,
    )


def validate_merchant_filter_ownership(
    db: Session, *, merchant_id: uuid.UUID, filters: DashboardFilters
) -> None:
    """Ensure filtered branch/cashier UUIDs belong strictly to the admin's merchant."""
    if filters.branch_id is not None:
        branch = db.get(Branch, filters.branch_id)
        if branch is None or branch.merchant_id != merchant_id:
            raise PermissionError("Branch does not belong to this merchant.")

    if filters.cashier_id is not None:
        cashier = db.get(User, filters.cashier_id)
        if cashier is None or cashier.merchant_id != merchant_id:
            raise PermissionError("Cashier does not belong to this merchant.")


def sweep_expired_sales_for_merchant(
    db: Session, merchant_id: uuid.UUID
) -> int:
    """Mark overdue pending sales as expired so dashboard counts stay accurate."""
    now = utc_now()
    result = db.execute(
        update(Sale)
        .where(
            Sale.merchant_id == merchant_id,
            Sale.status == SaleStatus.PENDING.value,
            Sale.expires_at.is_not(None),
            Sale.expires_at <= now,
        )
        .values(status=SaleStatus.EXPIRED.value, updated_at=now)
    )
    updated = int(result.rowcount or 0)
    if updated > 0:
        db.commit()
    return updated


def _build_sale_filter_clauses(
    merchant_id: uuid.UUID, filters: DashboardFilters
) -> list:
    clauses = [Sale.merchant_id == merchant_id]
    if filters.branch_id is not None:
        clauses.append(Sale.branch_id == filters.branch_id)
    if filters.cashier_id is not None:
        clauses.append(Sale.cashier_id == filters.cashier_id)
    if filters.status is not None:
        clauses.append(Sale.status == filters.status)
    if filters.date_pkt is not None:
        start_utc, end_utc = pkt_date_bounds_utc(filters.date_pkt)
        clauses.append(Sale.created_at >= start_utc)
        clauses.append(Sale.created_at < end_utc)
    return clauses


def get_dashboard_summary(
    db: Session,
    *,
    merchant_id: uuid.UUID,
    filters: DashboardFilters,
    sweep: bool = True,
) -> DashboardSummary:
    """Compute filtered summary totals and counts directly in PostgreSQL."""
    validate_merchant_filter_ownership(db, merchant_id=merchant_id, filters=filters)
    if sweep:
        sweep_expired_sales_for_merchant(db, merchant_id)

    clauses = _build_sale_filter_clauses(merchant_id, filters)
    stmt = select(
        func.count(Sale.id).label("total_count"),
        func.coalesce(
            func.sum(case((Sale.status == SaleStatus.PAID.value, 1), else_=0)), 0
        ).label("paid_count"),
        func.coalesce(
            func.sum(
                case(
                    (Sale.status == SaleStatus.PAID.value, Sale.amount_minor),
                    else_=0,
                )
            ),
            0,
        ).label("paid_total_minor"),
        func.coalesce(
            func.sum(case((Sale.status == SaleStatus.PENDING.value, 1), else_=0)), 0
        ).label("pending_count"),
        func.coalesce(
            func.sum(case((Sale.status == SaleStatus.EXPIRED.value, 1), else_=0)), 0
        ).label("expired_count"),
        func.coalesce(
            func.sum(
                case((Sale.status == SaleStatus.REVIEW_REQUIRED.value, 1), else_=0)
            ),
            0,
        ).label("review_required_count"),
        func.coalesce(
            func.sum(
                case((Sale.status == SaleStatus.CREATION_FAILED.value, 1), else_=0)
            ),
            0,
        ).label("creation_failed_count"),
    ).where(*clauses)

    row = db.execute(stmt).one()
    paid_minor = int(row.paid_total_minor or 0)
    return DashboardSummary(
        total_count=int(row.total_count or 0),
        paid_count=int(row.paid_count or 0),
        paid_total_minor=paid_minor,
        paid_total_formatted=format_pkr_minor(paid_minor),
        pending_count=int(row.pending_count or 0),
        expired_count=int(row.expired_count or 0),
        review_required_count=int(row.review_required_count or 0),
        creation_failed_count=int(row.creation_failed_count or 0),
    )


def list_branch_breakdown(
    db: Session,
    *,
    merchant_id: uuid.UUID,
    filters: DashboardFilters,
    sweep: bool = True,
) -> list[BranchSummaryRow]:
    """Return per-branch KPI totals matching all active dashboard filters."""
    validate_merchant_filter_ownership(db, merchant_id=merchant_id, filters=filters)
    if sweep:
        sweep_expired_sales_for_merchant(db, merchant_id)

    sale_clauses = _build_sale_filter_clauses(merchant_id, filters)
    join_cond = (Branch.id == Sale.branch_id)
    for clause in sale_clauses:
        join_cond = join_cond & clause

    branch_where = [Branch.merchant_id == merchant_id]
    if filters.branch_id is not None:
        branch_where.append(Branch.id == filters.branch_id)

    stmt = (
        select(
            Branch.id.label("branch_id"),
            Branch.code.label("branch_code"),
            Branch.name.label("branch_name"),
            Branch.city.label("city"),
            func.count(Sale.id).label("total_count"),
            func.coalesce(
                func.sum(case((Sale.status == SaleStatus.PAID.value, 1), else_=0)),
                0,
            ).label("paid_count"),
            func.coalesce(
                func.sum(
                    case(
                        (Sale.status == SaleStatus.PAID.value, Sale.amount_minor),
                        else_=0,
                    )
                ),
                0,
            ).label("paid_total_minor"),
            func.coalesce(
                func.sum(case((Sale.status == SaleStatus.PENDING.value, 1), else_=0)),
                0,
            ).label("pending_count"),
            func.coalesce(
                func.sum(case((Sale.status == SaleStatus.EXPIRED.value, 1), else_=0)),
                0,
            ).label("expired_count"),
            func.coalesce(
                func.sum(
                    case(
                        (Sale.status == SaleStatus.REVIEW_REQUIRED.value, 1), else_=0
                    )
                ),
                0,
            ).label("review_required_count"),
        )
        .select_from(Branch)
        .outerjoin(Sale, join_cond)
        .where(*branch_where)
        .group_by(Branch.id, Branch.code, Branch.name, Branch.city)
        .order_by(Branch.code.asc())
    )

    rows = db.execute(stmt).all()
    breakdown: list[BranchSummaryRow] = []
    for row in rows:
        paid_minor = int(row.paid_total_minor or 0)
        breakdown.append(
            BranchSummaryRow(
                branch_id=str(row.branch_id),
                branch_code=row.branch_code,
                branch_name=row.branch_name,
                city=row.city,
                total_count=int(row.total_count or 0),
                paid_count=int(row.paid_count or 0),
                paid_total_minor=paid_minor,
                paid_total_formatted=format_pkr_minor(paid_minor),
                pending_count=int(row.pending_count or 0),
                expired_count=int(row.expired_count or 0),
                review_required_count=int(row.review_required_count or 0),
            )
        )
    return breakdown


def list_dashboard_transactions(
    db: Session,
    *,
    merchant_id: uuid.UUID,
    filters: DashboardFilters,
    limit: int = 100,
    sweep: bool = True,
) -> list[dict[str, object]]:
    """List serialized transactions across authorized merchant branches."""
    validate_merchant_filter_ownership(db, merchant_id=merchant_id, filters=filters)
    if sweep:
        sweep_expired_sales_for_merchant(db, merchant_id)

    bounded_limit = min(max(limit, 1), 250)
    clauses = _build_sale_filter_clauses(merchant_id, filters)
    stmt = (
        select(Sale)
        .options(
            joinedload(Sale.branch),
            joinedload(Sale.cashier),
            joinedload(Sale.merchant),
        )
        .where(*clauses)
        .order_by(Sale.created_at.desc())
        .limit(bounded_limit)
    )
    sales = list(db.scalars(stmt).all())
    return [serialize_sale_state(sale) for sale in sales]


def list_merchant_cashiers(db: Session, merchant_id: uuid.UUID) -> list[User]:
    """Return all cashiers under a merchant for dashboard filter dropdowns."""
    stmt = (
        select(User)
        .options(joinedload(User.branch))
        .where(
            User.merchant_id == merchant_id,
            User.role == UserRole.CASHIER.value,
        )
        .order_by(User.full_name.asc())
    )
    return list(db.scalars(stmt).all())
