"""Idempotent demo seed script for Beacon development and rehearsal environments."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import hash_password
from app.db.models.branch import Branch
from app.db.models.merchant import Merchant, ProviderMode
from app.db.models.user import User, UserRole
from app.db.session import SessionLocal

DEMO_MERCHANT_SLUG = "al-khan-bakery"
DEMO_MERCHANT_NAME = "Al Khan Bakery"
DEMO_DEFAULT_PASSWORD = "BeaconDemo123!"

DEMO_BRANCHES = (
    ("BR-01", "Gulberg Branch", "Lahore"),
    ("BR-02", "DHA Branch", "Lahore"),
)

DEMO_USERS = (
    ("admin", "Head Office Admin", UserRole.ADMIN.value, None),
    ("cashier_gulberg", "Ayesha Khan", UserRole.CASHIER.value, "BR-01"),
    ("cashier_dha", "Bilal Ahmed", UserRole.CASHIER.value, "BR-02"),
)


def seed_demo_data(
    db: Session, settings: Settings | None = None
) -> dict[str, int]:
    """Idempotently seed one demo merchant, two branches, one admin, and two cashiers."""
    resolved = settings or get_settings()
    if resolved.app_env.strip().lower() == "production":
        raise RuntimeError(
            "Refusing to seed demo fixtures when APP_ENV is 'production'."
        )

    merchant = db.scalars(
        select(Merchant).where(Merchant.slug == DEMO_MERCHANT_SLUG)
    ).first()
    if merchant is not None and merchant.provider_mode == ProviderMode.LIVE.value:
        raise RuntimeError(
            "Refusing to seed demo fixtures against a live-mode merchant."
        )

    created_count = 0
    if merchant is None:
        merchant = Merchant(
            name=DEMO_MERCHANT_NAME,
            slug=DEMO_MERCHANT_SLUG,
            provider_key="mock",
            provider_mode=ProviderMode.SIMULATED.value,
            provider_merchant_ref="DEMO-ALKHAN-001",
            is_active=True,
        )
        db.add(merchant)
        db.flush()
        created_count += 1
    else:
        merchant.name = DEMO_MERCHANT_NAME
        merchant.is_active = True

    branch_by_code: dict[str, Branch] = {}
    for code, name, city in DEMO_BRANCHES:
        branch = db.scalars(
            select(Branch).where(
                Branch.merchant_id == merchant.id,
                Branch.code == code,
            )
        ).first()
        if branch is None:
            branch = Branch(
                merchant_id=merchant.id,
                code=code,
                name=name,
                city=city,
                is_active=True,
            )
            db.add(branch)
            db.flush()
            created_count += 1
        else:
            branch.name = name
            branch.city = city
            branch.is_active = True
        branch_by_code[code] = branch

    for username, full_name, role, branch_code in DEMO_USERS:
        branch_id = branch_by_code[branch_code].id if branch_code else None
        user = db.scalars(select(User).where(User.username == username)).first()
        if user is None:
            user = User(
                merchant_id=merchant.id,
                branch_id=branch_id,
                username=username,
                full_name=full_name,
                role=role,
                password_hash=hash_password(DEMO_DEFAULT_PASSWORD),
                is_active=True,
            )
            db.add(user)
            db.flush()
            created_count += 1
        else:
            user.merchant_id = merchant.id
            user.branch_id = branch_id
            user.full_name = full_name
            user.role = role
            user.is_active = True

    db.commit()

    merchant_count = db.scalar(
        select(func.count()).select_from(Merchant).where(Merchant.id == merchant.id)
    )
    branch_count = db.scalar(
        select(func.count()).select_from(Branch).where(Branch.merchant_id == merchant.id)
    )
    user_count = db.scalar(
        select(func.count()).select_from(User).where(User.merchant_id == merchant.id)
    )
    db.rollback()
    return {
        "merchants": int(merchant_count or 0),
        "branches": int(branch_count or 0),
        "users": int(user_count or 0),
        "created": created_count,
    }


def main() -> None:
    """CLI entrypoint for seeding demo data."""
    with SessionLocal() as db:
        summary = seed_demo_data(db)
    print(
        "Beacon demo seed complete:",
        f"merchants={summary['merchants']}",
        f"branches={summary['branches']}",
        f"users={summary['users']}",
        f"created={summary['created']}",
    )
    print("Demo logins (password: BeaconDemo123!):")
    print("  - admin (Head Office Admin)")
    print("  - cashier_gulberg (BR-01 Gulberg Branch)")
    print("  - cashier_dha (BR-02 DHA Branch)")


if __name__ == "__main__":
    main()
