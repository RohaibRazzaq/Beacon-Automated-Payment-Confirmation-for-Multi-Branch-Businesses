"""Pytest fixtures for Beacon Day 1 tests using isolated beacon_test database."""

from collections.abc import Generator
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.db.session import get_db
from app.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent


def _resolve_test_database_url() -> str:
    url_str = os.environ.get("TEST_DATABASE_URL") or get_settings().test_database_url
    parsed = make_url(url_str)
    if not parsed.database or not parsed.database.endswith("_test"):
        raise RuntimeError(
            f"Refusing to run tests against non-test database: {parsed.database!r}"
        )
    return url_str


@pytest.fixture(scope="session")
def db_engine() -> Generator[Engine, None, None]:
    """Migrate beacon_test with Alembic once per test session."""
    test_url = _resolve_test_database_url()
    alembic_url = (
        make_url(test_url)
        .update_query_dict({"connect_timeout": "3"})
        .render_as_string(hide_password=False)
    )
    prev_db_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = alembic_url
    try:
        alembic_cfg = Config(str(ROOT_DIR / "alembic.ini"))
        command.upgrade(alembic_cfg, "head")
    finally:
        if prev_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_db_url

    engine = create_engine(
        test_url,
        pool_pre_ping=True,
        future=True,
        connect_args={
            "connect_timeout": 3,
            "options": "-c lock_timeout=5000 -c statement_timeout=10000",
        },
    )
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_session(db_engine: Engine) -> Generator[Session, None, None]:
    """Provide a clean database state and SQLAlchemy session per test."""
    TestSessionLocal = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        class_=Session,
    )
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE mock_provider_transactions, reconciliation_tasks, "
                "payment_events, sales, user_sessions, users, branches, merchants "
                "RESTART IDENTITY CASCADE"
            )
        )
    with TestSessionLocal() as session:
        yield session


@pytest.fixture()
def client(db_engine: Engine, db_session: Session) -> Generator[TestClient, None, None]:
    """Provide a FastAPI TestClient wired to the isolated beacon_test database."""
    TestSessionLocal = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        class_=Session,
    )
    app = create_app()

    def override_get_db() -> Generator[Session, None, None]:
        with TestSessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
