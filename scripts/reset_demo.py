"""Safe, repeatable setup and reset script for Beacon's simulated demo environment."""

import argparse
import os
from pathlib import Path
import sys

from alembic import command
from alembic.config import Config
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.core.config import Settings, get_settings
from app.db.models.merchant import Merchant, ProviderMode
from app.db.models.sale import Sale
from app.db.session import SessionLocal
from scripts.seed_demo import seed_demo_data

_ALLOWED_RESET_ENVS = {"development", "dev", "local", "test"}
_ALLOWED_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class DemoResetSafetyError(RuntimeError):
    """Raised when resetting demo data is blocked to protect live or remote environments."""


def validate_demo_reset_safety(
    db: Session | None,
    settings: Settings,
    *,
    database_url: str,
) -> None:
    """Block demo reset unless environment, DB host, keys, and merchants are strictly local/simulated."""
    env_name = settings.app_env.strip().lower()
    if env_name not in _ALLOWED_RESET_ENVS:
        raise DemoResetSafetyError(
            f"Refusing demo reset: APP_ENV='{settings.app_env}' is not a local demo/test environment."
        )

    parsed_url = make_url(database_url)
    host = (parsed_url.host or "").strip().lower()
    if host not in _ALLOWED_LOCAL_HOSTS:
        raise DemoResetSafetyError(
            f"Refusing demo reset: database host '{host or '<empty>'}' is not localhost/127.0.0.1."
        )

    if settings.default_provider_key.strip().lower() != "mock":
        raise DemoResetSafetyError(
            f"Refusing demo reset: DEFAULT_PROVIDER_KEY='{settings.default_provider_key}' is not 'mock'."
        )

    if any(
        bool(val.strip())
        for val in (
            settings.payfast_pk_base_url,
            settings.payfast_pk_merchant_id,
            settings.payfast_pk_secured_key,
            settings.payfast_pk_webhook_secret,
            settings.safepay_aggregator_id,
            settings.safepay_aggregator_secret_key,
            settings.safepay_webhook_secret,
        )
    ):
        raise DemoResetSafetyError(
            "Refusing demo reset while real provider credentials or webhook secrets are configured."
        )

    if db is not None:
        merchants = list(db.scalars(select(Merchant)).all())
        for merchant in merchants:
            if (
                merchant.provider_mode != ProviderMode.SIMULATED.value
                or merchant.provider_key != "mock"
            ):
                raise DemoResetSafetyError(
                    f"Refusing demo reset: merchant '{merchant.slug}' is configured as "
                    f"provider='{merchant.provider_key}' mode='{merchant.provider_mode}'."
                )


def reset_demo_environment(
    db: Session,
    settings: Settings | None = None,
    *,
    database_url: str | None = None,
) -> dict[str, object]:
    """Safely wipe simulated demo tables and re-seed clean Al Khan Bakery demo fixtures."""
    resolved = settings or get_settings()
    target_url = database_url or resolved.database_url
    validate_demo_reset_safety(db, resolved, database_url=target_url)
    db.rollback()

    db.execute(
        text(
            "TRUNCATE TABLE mock_provider_transactions, reconciliation_tasks, "
            "payment_events, sales, user_sessions, users, branches, merchants "
            "RESTART IDENTITY CASCADE"
        )
    )
    db.commit()

    seeded = seed_demo_data(db, resolved)
    remaining_sales = int(db.scalar(select(func.count()).select_from(Sale)) or 0)
    db.rollback()
    assert remaining_sales == 0

    return {
        "merchants": seeded["merchants"],
        "branches": seeded["branches"],
        "users": seeded["users"],
        "sales_after_reset": remaining_sales,
        "provider_mode": ProviderMode.SIMULATED.value,
    }


def main() -> int:
    """Run migrations if requested and reset local demo database cleanly."""
    parser = argparse.ArgumentParser(
        description="Safely reset Beacon's local simulated demo database."
    )
    parser.add_argument(
        "--skip-migrate",
        action="store_true",
        help="Skip running 'alembic upgrade head' before resetting demo data.",
    )
    args = parser.parse_args()

    settings = get_settings()
    validate_demo_reset_safety(None, settings, database_url=settings.database_url)

    if not args.skip_migrate:
        mig_url = (
            make_url(settings.database_url)
            .update_query_dict({"connect_timeout": "3"})
            .render_as_string(hide_password=False)
        )
        prev = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = mig_url
        try:
            command.upgrade(Config(str(ROOT_DIR / "alembic.ini")), "head")
        finally:
            if prev is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = prev

    with SessionLocal() as db:
        summary = reset_demo_environment(
            db, settings=settings, database_url=settings.database_url
        )

    print(
        "Beacon demo reset complete (SIMULATED PAYMENTS):",
        f"merchants={summary['merchants']}",
        f"branches={summary['branches']}",
        f"users={summary['users']}",
        f"sales_after_reset={summary['sales_after_reset']}",
    )
    print("Demo accounts (password: BeaconDemo123!):")
    print("  - admin (Head Office Dashboard: http://127.0.0.1:8000/admin)")
    print("  - cashier_gulberg (BR-01 Counter: http://127.0.0.1:8000/cashier)")
    print("  - cashier_dha (BR-02 Counter: http://127.0.0.1:8000/cashier)")
    print("  - Simulator: http://127.0.0.1:8000/simulator")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
