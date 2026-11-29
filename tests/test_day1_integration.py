"""PostgreSQL + FastAPI integration & adversarial tests for Day 1 foundation."""

from datetime import timedelta
import re

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import hash_password, hash_session_token
from app.core.time import utc_now
from app.db.models.branch import Branch
from app.db.models.merchant import Merchant, ProviderMode
from app.db.models.payment_event import EventProcessingStatus, PaymentEvent
from app.db.models.sale import Sale, SaleStatus
from app.db.models.user import User, UserRole, UserSession
from app.services.auth_service import SESSION_COOKIE_NAME, assert_branch_access
from scripts.seed_demo import DEMO_DEFAULT_PASSWORD, seed_demo_data

pytestmark = pytest.mark.integration


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match is not None, "CSRF hidden input missing from HTML response."
    return match.group(1)


def test_health_endpoint_reports_connected_db_and_placeholders_unconfigured(
    client: TestClient,
) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["status"] == "ok"
    assert payload["database"] == "connected"
    assert payload["timezone"] == "Asia/Karachi"
    assert payload["payfast_pk_configured"] is False


def test_auth_login_logout_cookie_replay_and_invalid_credentials(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))

    # Wrong password -> uniform 401
    bad_pw = client.post(
        "/login",
        data={"username": "admin", "password": "wrong-password"},
        follow_redirects=False,
    )
    assert bad_pw.status_code == 401
    assert "Invalid username or password." in bad_pw.text

    # Unknown username -> identical uniform 401
    bad_user = client.post(
        "/login",
        data={"username": "nonexistent_user", "password": "wrong-password"},
        follow_redirects=False,
    )
    assert bad_user.status_code == 401
    assert "Invalid username or password." in bad_user.text

    # Valid cashier login -> 303 /cashier with bound branch & SIMULATED PAYMENTS badge
    cashier_login = client.post(
        "/login",
        data={"username": "cashier_gulberg", "password": DEMO_DEFAULT_PASSWORD},
        follow_redirects=False,
    )
    assert cashier_login.status_code == 303
    assert cashier_login.headers["location"] == "/cashier"
    cashier_cookie = cashier_login.cookies.get(SESSION_COOKIE_NAME)
    assert cashier_cookie

    cashier_page = client.get("/cashier")
    assert cashier_page.status_code == 200
    assert "Gulberg Branch" in cashier_page.text
    assert "SIMULATED PAYMENTS" in cashier_page.text
    csrf = _extract_csrf(cashier_page.text)

    # Logout without CSRF -> 403 and session remains active
    bad_logout = client.post(
        "/logout",
        data={"csrf_token": "wrong-csrf"},
        follow_redirects=False,
    )
    assert bad_logout.status_code == 403
    assert client.get("/cashier").status_code == 200

    # Logout with valid CSRF -> revokes DB session and blocks cookie replay
    ok_logout = client.post(
        "/logout",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert ok_logout.status_code == 303
    assert ok_logout.headers["location"] == "/login?logged_out=1"

    # Replay old cookie explicitly -> rejected and redirected to /login
    client.cookies.clear()
    replay = client.get(
        "/cashier",
        cookies={SESSION_COOKIE_NAME: cashier_cookie},
        follow_redirects=False,
    )
    assert replay.status_code == 303
    assert replay.headers["location"] == "/login"

    # Forged cookie -> rejected
    forged = client.get(
        "/admin",
        cookies={SESSION_COOKIE_NAME: "forged-token-123"},
        follow_redirects=False,
    )
    assert forged.status_code == 303
    assert forged.headers["location"] == "/login"

    # Expired session in DB -> rejected
    admin_user = db_session.scalars(select(User).where(User.username == "admin")).one()
    expired_raw = "expired-raw-token"
    db_session.add(
        UserSession(
            user_id=admin_user.id,
            token_hash=hash_session_token(expired_raw),
            created_at=utc_now() - timedelta(hours=24),
            expires_at=utc_now() - timedelta(minutes=1),
        )
    )
    db_session.commit()
    expired_resp = client.get(
        "/admin",
        cookies={SESSION_COOKIE_NAME: expired_raw},
        follow_redirects=False,
    )
    assert expired_resp.status_code == 303
    assert expired_resp.headers["location"] == "/login"

    # Inactive user blocked from login
    admin_user.is_active = False
    db_session.commit()
    disabled_login = client.post(
        "/login",
        data={"username": "admin", "password": DEMO_DEFAULT_PASSWORD},
        follow_redirects=False,
    )
    assert disabled_login.status_code == 401


def test_role_and_branch_access_boundaries(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))

    # Unauthenticated requests redirect to /login
    assert client.get("/admin", follow_redirects=False).status_code == 303
    assert client.get("/cashier", follow_redirects=False).status_code == 303

    # Cashier cannot view /admin or POST /admin/branches
    client.post(
        "/login",
        data={"username": "cashier_gulberg", "password": DEMO_DEFAULT_PASSWORD},
        follow_redirects=False,
    )
    assert client.get("/admin", follow_redirects=False).status_code == 403
    assert (
        client.post(
            "/admin/branches",
            data={"code": "BR-99", "name": "Rogue", "city": "Lahore", "csrf_token": "x"},
            follow_redirects=False,
        ).status_code
        == 403
    )

    # Admin cannot view /cashier
    client.cookies.clear()
    client.post(
        "/login",
        data={"username": "admin", "password": DEMO_DEFAULT_PASSWORD},
        follow_redirects=False,
    )
    assert client.get("/cashier", follow_redirects=False).status_code == 403

    # Server-side assert_branch_access enforces merchant and branch isolation
    admin_user = db_session.scalars(select(User).where(User.username == "admin")).one()
    cashier_gulberg = db_session.scalars(
        select(User).where(User.username == "cashier_gulberg")
    ).one()
    br_01 = db_session.scalars(select(Branch).where(Branch.code == "BR-01")).one()
    br_02 = db_session.scalars(select(Branch).where(Branch.code == "BR-02")).one()

    other_merchant = Merchant(
        name="Other Merchant",
        slug="other-merchant",
        provider_key="mock",
        provider_mode=ProviderMode.SIMULATED.value,
    )
    db_session.add(other_merchant)
    db_session.flush()
    other_branch = Branch(
        merchant_id=other_merchant.id, code="BR-01", name="Other BR-01", city="Karachi"
    )
    db_session.add(other_branch)
    db_session.commit()

    # Admin allowed across own branches, denied on other merchant's branch
    assert_branch_access(admin_user, br_01.id, br_01.merchant_id)
    assert_branch_access(admin_user, br_02.id, br_02.merchant_id)
    with pytest.raises(PermissionError):
        assert_branch_access(admin_user, other_branch.id, other_branch.merchant_id)

    # Cashier allowed ONLY on own bound branch
    assert_branch_access(cashier_gulberg, br_01.id, br_01.merchant_id)
    with pytest.raises(PermissionError):
        assert_branch_access(cashier_gulberg, br_02.id, br_02.merchant_id)
    with pytest.raises(PermissionError):
        assert_branch_access(cashier_gulberg, other_branch.id, other_branch.merchant_id)


def test_unlimited_branches_and_validation_conflicts(
    client: TestClient, db_session: Session
) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))

    client.post(
        "/login",
        data={"username": "admin", "password": DEMO_DEFAULT_PASSWORD},
        follow_redirects=False,
    )
    dash = client.get("/admin")
    assert dash.status_code == 200
    assert "2 Active Branches" in dash.text
    csrf = _extract_csrf(dash.text)

    # Add 3rd, 4th, and 5th branches (proves no branch cap)
    for idx, (code, name, city) in enumerate(
        [
            ("BR-03", "Model Town Branch", "Lahore"),
            ("BR-04", "Clifton Branch", "Karachi"),
            ("BR-05", "F-7 Markaz Branch", "Islamabad"),
        ],
        start=3,
    ):
        resp = client.post(
            "/admin/branches",
            data={"code": code, "name": name, "city": city, "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/admin?branch_created=1"
        updated_dash = client.get("/admin")
        assert f"{idx} Active Branches" in updated_dash.text
        assert name in updated_dash.text

    # Duplicate code (case-insensitive) -> 409 conflict
    dup_resp = client.post(
        "/admin/branches",
        data={"code": "br-03", "name": "Duplicate", "city": "Lahore", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert dup_resp.status_code == 409
    assert "already exists" in dup_resp.text

    # Blank code -> 400 validation error
    blank_resp = client.post(
        "/admin/branches",
        data={"code": "   ", "name": "Empty Code", "city": "Lahore", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert blank_resp.status_code == 400

    # Invalid CSRF -> 403
    bad_csrf = client.post(
        "/admin/branches",
        data={"code": "BR-06", "name": "Bad CSRF", "city": "Lahore", "csrf_token": "bad"},
        follow_redirects=False,
    )
    assert bad_csrf.status_code == 403

    # A second merchant can still use code BR-01
    second_merchant = Merchant(
        name="Karachi Sweets",
        slug="karachi-sweets",
        provider_key="mock",
        provider_mode=ProviderMode.SIMULATED.value,
    )
    db_session.add(second_merchant)
    db_session.flush()
    db_session.add(
        Branch(
            merchant_id=second_merchant.id,
            code="BR-01",
            name="Saddar Branch",
            city="Karachi",
        )
    )
    db_session.commit()


def test_database_integrity_constraints_adversarial(db_session: Session) -> None:
    seed_demo_data(db_session, Settings(_env_file=None, app_env="development"))
    merchant = db_session.scalars(
        select(Merchant).where(Merchant.slug == "al-khan-bakery")
    ).one()
    br_01 = db_session.scalars(select(Branch).where(Branch.code == "BR-01")).one()
    cashier = db_session.scalars(
        select(User).where(User.username == "cashier_gulberg")
    ).one()

    # 1. Cashier with branch_id=None rejected
    db_session.add(
        User(
            merchant_id=merchant.id,
            branch_id=None,
            username="bad_cashier",
            full_name="Bad Cashier",
            role=UserRole.CASHIER.value,
            password_hash=hash_password("pw"),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # 2. Admin with branch_id set rejected
    db_session.add(
        User(
            merchant_id=merchant.id,
            branch_id=br_01.id,
            username="bad_admin",
            full_name="Bad Admin",
            role=UserRole.ADMIN.value,
            password_hash=hash_password("pw"),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # 3. Cashier assigned to branch of another merchant rejected by composite FK
    other_merchant = Merchant(
        name="Other Shop",
        slug="other-shop",
        provider_key="mock",
        provider_mode=ProviderMode.SIMULATED.value,
    )
    db_session.add(other_merchant)
    db_session.flush()
    other_branch = Branch(
        merchant_id=other_merchant.id,
        code="BR-X",
        name="Other Branch",
        city="Lahore",
    )
    db_session.add(other_branch)
    db_session.commit()

    db_session.add(
        User(
            merchant_id=merchant.id,
            branch_id=other_branch.id,
            username="cross_merchant_cashier",
            full_name="Cross Merchant",
            role=UserRole.CASHIER.value,
            password_hash=hash_password("pw"),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # 4. Sale amount_minor <= 0 rejected
    db_session.add(
        Sale(
            merchant_id=merchant.id,
            branch_id=br_01.id,
            cashier_id=cashier.id,
            reference="REF-ZERO",
            idempotency_key="idem-zero",
            amount_minor=0,
            currency="PKR",
            status=SaleStatus.CREATING.value,
            provider_key="mock",
            provider_mode=ProviderMode.SIMULATED.value,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # 5. Non-PKR sale rejected
    db_session.add(
        Sale(
            merchant_id=merchant.id,
            branch_id=br_01.id,
            cashier_id=cashier.id,
            reference="REF-ZAR",
            idempotency_key="idem-zar",
            amount_minor=10000,
            currency="ZAR",
            status=SaleStatus.CREATING.value,
            provider_key="mock",
            provider_mode=ProviderMode.SIMULATED.value,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # 6. Paid sale missing paid_at/provider_payment_id rejected
    db_session.add(
        Sale(
            merchant_id=merchant.id,
            branch_id=br_01.id,
            cashier_id=cashier.id,
            reference="REF-NO-EVIDENCE",
            idempotency_key="idem-no-ev",
            amount_minor=10000,
            currency="PKR",
            status=SaleStatus.PAID.value,
            provider_key="mock",
            provider_mode=ProviderMode.SIMULATED.value,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # 7. Duplicate provider_payment_id across two sales rejected
    now = utc_now()
    db_session.add(
        Sale(
            merchant_id=merchant.id,
            branch_id=br_01.id,
            cashier_id=cashier.id,
            reference="REF-PAY-1",
            idempotency_key="idem-p1",
            amount_minor=200000,
            currency="PKR",
            status=SaleStatus.PAID.value,
            provider_key="mock",
            provider_mode=ProviderMode.SIMULATED.value,
            provider_payment_id="MOCKPAY-SHARED",
            paid_at=now,
        )
    )
    db_session.commit()

    db_session.add(
        Sale(
            merchant_id=merchant.id,
            branch_id=br_01.id,
            cashier_id=cashier.id,
            reference="REF-PAY-2",
            idempotency_key="idem-p2",
            amount_minor=200000,
            currency="PKR",
            status=SaleStatus.PAID.value,
            provider_key="mock",
            provider_mode=ProviderMode.SIMULATED.value,
            provider_payment_id="MOCKPAY-SHARED",
            paid_at=now,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # 8. PaymentEvent duplicate provider_event_id rejected,
    #    while multiple events for same provider_payment_id succeed
    db_session.add(
        PaymentEvent(
            merchant_id=merchant.id,
            provider_key="mock",
            provider_event_id="EVT-1",
            provider_payment_id="MOCKPAY-MULTI",
            event_type="payment.pending",
            signature_valid=True,
            raw_headers={},
            raw_body="{}",
            processing_status=EventProcessingStatus.PROCESSED.value,
        )
    )
    db_session.commit()

    db_session.add(
        PaymentEvent(
            merchant_id=merchant.id,
            provider_key="mock",
            provider_event_id="EVT-2",
            provider_payment_id="MOCKPAY-MULTI",
            event_type="payment.paid",
            signature_valid=True,
            raw_headers={},
            raw_body="{}",
            processing_status=EventProcessingStatus.PROCESSED.value,
        )
    )
    db_session.commit()

    db_session.add(
        PaymentEvent(
            merchant_id=merchant.id,
            provider_key="mock",
            provider_event_id="EVT-2",
            provider_payment_id="MOCKPAY-MULTI",
            event_type="payment.paid",
            signature_valid=True,
            raw_headers={},
            raw_body="{}",
            processing_status=EventProcessingStatus.RECEIVED.value,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_seed_demo_idempotency_and_production_safety_guard(
    db_session: Session,
) -> None:
    dev_settings = Settings(_env_file=None, app_env="development")
    first = seed_demo_data(db_session, dev_settings)
    assert first == {"merchants": 1, "branches": 2, "users": 3, "created": 6}

    second = seed_demo_data(db_session, dev_settings)
    assert second == {"merchants": 1, "branches": 2, "users": 3, "created": 0}

    prod_settings = Settings(_env_file=None, app_env="production")
    with pytest.raises(RuntimeError):
        seed_demo_data(db_session, prod_settings)

    merchant = db_session.scalars(
        select(Merchant).where(Merchant.slug == "al-khan-bakery")
    ).one()
    merchant.provider_mode = ProviderMode.LIVE.value
    db_session.commit()

    with pytest.raises(RuntimeError):
        seed_demo_data(db_session, dev_settings)
