# Day 1 Foundation Adversarial Test Cases & Verification Report

**Date:** 2026-11-29 (Asia/Karachi)  
**Module / Milestone:** Day 1 — Provider Feasibility, Docker PostgreSQL Foundation, Auth/Sessions, Unlimited Branches, Provider Adapter & Sale Lifecycle  
**Verification Mode:** Simulated Payments (`provider_key="mock"`, `provider_mode="simulated"` — mimicking PayFast Pakistan's Raast P2M conceptual flow; real PayFast Pakistan & Safepay sandbox credentials pending)

---

## 1. Environment & Verification Commands Executed

All commands below were executed after all Day 1 code edits:

1. **Docker PostgreSQL 16 Container & Databases:**
   - `docker-compose up -d --wait` -> `Container beacon-postgres Healthy`
   - `docker-compose ps` -> `beacon-postgres` (`postgres:16-alpine`) `Up (healthy)` on `127.0.0.1:5432`
   - `docker exec beacon-postgres psql -U beacon -d beacon -c "\l"` -> verified both `beacon` and `beacon_test` databases exist (`UTF8`).
2. **Alembic Schema Migration:**
   - `.venv\Scripts\alembic.exe upgrade head` -> `Running upgrade -> 0001_initial_schema, Initial Beacon schema.` (exit code `0`)
   - `.venv\Scripts\alembic.exe current` -> `0001_initial_schema (head)` (exit code `0`)
3. **Demo Seed Idempotency:**
   - Run 1: `.venv\Scripts\python.exe -m scripts.seed_demo` -> `Beacon demo seed complete: merchants=1 branches=2 users=3 created=6` (exit code `0`)
   - Run 2: `.venv\Scripts\python.exe -m scripts.seed_demo` -> `Beacon demo seed complete: merchants=1 branches=2 users=3 created=0` (exit code `0`)
4. **Full Automated Test Suite (Isolated `beacon_test` DB + Unit Tests):**
   - `.venv\Scripts\pytest.exe -v` -> **17 passed, 0 failed, 0 skipped** in `8.65s` (exit code `0`).
5. **Live Uvicorn Server Smoke Probe:**
   - Started `.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000` in a single command, probed endpoints, and terminated cleanly:
     - `GET http://127.0.0.1:8000/health` -> `200 OK`, body: `{"status":"ok","database":"connected","environment":"development","timezone":"Asia/Karachi","payfast_pk_configured":false}`
     - `GET http://127.0.0.1:8000/login` -> `200 OK`, HTML contains `Sign in to Beacon` (`HAS_SIGN_IN=True`).

---

## 2. Adversarial Test Matrix (`tests/test_day1_unit.py` — 11 Automated Tests)

| ID | Test Function | Scenario / Adversarial Input | Expected Outcome | Observed Result |
| :--- | :--- | :--- | :--- | :--- |
| U-01 | `test_sqlalchemy_mappers_configure_without_warnings` | Configure all ORM mappers with `SAWarning` treated as assertion failure | Zero mapper/relationship/FK warnings | **PASS** |
| U-02 | `test_config_payfast_pk_placeholders_default_unconfigured` | Empty or whitespace-only `PAYFAST_PK_*` fields vs all 3 required fields populated | `payfast_pk_configured()` returns `False` unless all 3 are non-empty | **PASS** |
| U-03 | `test_password_hashing_and_malformed_inputs` | Salted `scrypt` hashing; wrong password, empty input, malformed hash string (`scrypt$bad$8$1$aa$bb`), empty password hash attempt | Distinct salted hashes; malformed/wrong passwords safely return `False`; empty password raises `ValueError` | **PASS** |
| U-04 | `test_csrf_token_generation_and_verification` | Valid CSRF token vs tampered token, `None`, empty string, and token bound to a different session hash | Only matching session's token returns `True` | **PASS** |
| U-05 | `test_pkt_timezone_midnight_rollover_and_pkr_formatting` | `2026-11-29 01:00+05:00` (`2026-11-28 20:00Z`) and `2026-11-28 23:59:59+05:00` (`2026-11-28 18:59:59Z`) against `pkt_date_bounds_utc`; `format_pkt(None)`; `format_pkr_minor` (`200000`, `200050`, `5`) | Midnight rollover maps to correct PKT calendar day; minor units format accurately (`PKR 2,000.00`, `PKR 2,000.50`, `PKR 0.05`) | **PASS** |
| U-06 | `test_mock_adapter_create_dynamic_qr_valid_and_invalid` | Valid PKR request vs `currency="ZAR"` vs `amount_minor=0` | Valid returns `CREATED` with `MOCKQR-` ID and `BEACON-SIMULATED-RAAST` payload; invalid returns `REJECTED` | **PASS** |
| U-07 | `test_mock_adapter_webhook_verification_and_tamper_resistance` | Valid `X-Beacon-Mock-*` headers, lowercase headers, tampered JSON body, wrong secret, missing `Event-Id`/`Timestamp`/`Signature`, and >300s stale timestamp (305s) | Valid & case-insensitive headers pass; all tampered, wrong-secret, missing-header, and stale-timestamp inputs rejected | **PASS** |
| U-08 | `test_mock_adapter_normalize_event_and_status_stub` | Lowercase `"pkr"` currency + ISO-8601 `"Z"` timestamp + `get_payment_status` lookup | Normalizes to `PAID` / `"PKR"` / UTC `occurred_at`; status stub returns `found=False`, `UNKNOWN`, `simulated=True` | **PASS** |
| U-09 | `test_provider_registry_blocks_unconfigured_real_providers` | Request `"mock"`, `"payfast_pk"`, `"safepay"`, and `"unknown_gw"` adapters | `"mock"` returns `MockProviderAdapter`; all unverified/unknown keys raise `ProviderNotConfiguredError` | **PASS** |
| U-10 | `test_sale_lifecycle_creation_transitions` | `CREATING` -> `CREATED`/`REJECTED`/`AMBIGUOUS`, plus invalid `apply_creation_result` from `PENDING` | Maps to `PENDING`, `CREATION_FAILED`, `REVIEW_REQUIRED`; raises `SaleTransitionError` from non-`CREATING` state | **PASS** |
| U-11 | `test_sale_lifecycle_payment_invariants_and_adversarial_edges` | Duplicate `PAID` (same ID), conflicting `PAID` (different ID), `PENDING`/`FAILED`/`EXPIRED` arriving after `PAID`, wrong `amount_minor`, wrong `currency="ZAR"`, `provider_payment_id=None`, late `PAID` after `EXPIRED`, `PENDING -> EXPIRED`, and illegal terminal transitions | Same-ID duplicate is idempotent no-op; conflicting payment ID raises `SaleTransitionError`; post-`PAID` non-paid events ignored; mismatches & late `PAID` after local expiry route to `REVIEW_REQUIRED`; terminal states protected | **PASS** |

---

## 3. Adversarial PostgreSQL & HTTP Integration Matrix (`tests/test_day1_integration.py` — 6 Automated Tests)

| ID | Test Function | Scenario / Adversarial Input | Expected Outcome | Observed Result |
| :--- | :--- | :--- | :--- | :--- |
| I-01 | `test_health_endpoint_reports_connected_db_and_placeholders_unconfigured` | `GET /health` against live PostgreSQL (`beacon_test`) | HTTP `200`, `"status": "ok"`, `"database": "connected"`, `"timezone": "Asia/Karachi"`, `"payfast_pk_configured": false` | **PASS** |
| I-02 | `test_auth_login_logout_cookie_replay_and_invalid_credentials` | Wrong password, unknown username, valid cashier login, mode badge check, `POST /logout` with bad CSRF, valid CSRF logout, old cookie replay after logout, forged cookie, expired DB session, and deactivated user login | Uniform `401` on bad credentials; bad CSRF logout returns `403` without revoking; valid logout revokes DB session and blocks cookie replay; forged/expired/inactive sessions rejected | **PASS** |
| I-03 | `test_role_and_branch_access_boundaries` | Unauthenticated `/admin` & `/cashier`; cashier hitting `GET /admin` and `POST /admin/branches`; admin hitting `GET /cashier`; `assert_branch_access` across same-merchant vs cross-merchant branches | Unauthenticated redirects `303 /login`; cross-role requests return `403`; `assert_branch_access` strictly enforces merchant and cashier-branch boundaries | **PASS** |
| I-04 | `test_unlimited_branches_and_validation_conflicts` | Admin creates `BR-03`, `BR-04`, `BR-05` (no branch cap); duplicate lowercase `br-03`; blank code; invalid CSRF; second merchant creating `BR-01` | Unlimited branches succeed (`5 Active Branches`); duplicate code returns `409`; blank code returns `400`; bad CSRF returns `403`; second merchant `BR-01` succeeds | **PASS** |
| I-05 | `test_database_integrity_constraints_adversarial` | Direct DB attempts: cashier with `branch_id=NULL`; admin with `branch_id` set; cashier bound to another merchant's branch; `amount_minor=0`; `currency="ZAR"`; `status="paid"` missing evidence; two sales sharing one `provider_payment_id`; duplicate `provider_event_id` vs two distinct events sharing one `provider_payment_id` | All invalid rows rejected with PostgreSQL `IntegrityError`; multiple distinct events sharing the same `provider_payment_id` succeed cleanly | **PASS** |
| I-06 | `test_seed_demo_idempotency_and_production_safety_guard` | Run `seed_demo_data` twice in development; run under `app_env="production"`; run against `provider_mode="live"` merchant | Second dev run creates `0` rows (`1` merchant, `2` branches, `3` users); production env and live merchant raise `RuntimeError` | **PASS** |

---

## 4. Honest Coverage Scope & Manual Checks

- **Verified Automatically:**
  - PostgreSQL 16 Docker provisioning (`beacon` & `beacon_test`), Alembic migration (`0001_initial_schema`), idempotent demo seed, 11 unit tests, 6 PostgreSQL/FastAPI integration tests, and live Uvicorn HTTP probe (`/health` and `/login`).
- **Not Yet Verified Manually / Deferred to Days 2–7:**
  - Interactive visual rendering check in a real desktop/mobile browser (layout responsiveness and form interactions were checked via HTML assertions in `TestClient`, not visually rendered in Chrome).
  - Live PayFast Pakistan (`gopayfast.com`) or Safepay (`getsafepay.com`) sandbox HTTP API calls — Day 1 operates strictly in **Simulated Payments** mode while waiting on provider sandbox access & official Raast docs (documented in `docs/provider-feasibility.md`).
  - Sale creation, dynamic QR rendering, simulator webhook delivery, SSE live cashier updates, head-office transaction filtering, and reconciliation worker loops (scheduled for Days 2–5).

---

## 5. Day 1 Exit Evidence Checklist

- [x] Application starts and responds on `/health` (`200 OK`, PostgreSQL connected) and `/login` (`200 OK`).
- [x] Alembic migration `0001_initial_schema` applies cleanly on PostgreSQL.
- [x] Demo merchant (`Al Khan Bakery`), branches (`BR-01`, `BR-02`), admin (`admin`), and branch-locked cashiers (`cashier_gulberg`, `cashier_dha`) seed idempotently and log in.
- [x] Unlimited branches supported per merchant (`admin` creates `BR-03`, `BR-04`, `BR-05`).
- [x] Provider feasibility findings (including PayFast South Africa vs PayFast Pakistan clarification and Safepay fallback separation) documented in `docs/provider-feasibility.md`.
- [x] All 17 automated unit and adversarial PostgreSQL integration tests pass (`0` failed, `0` skipped).
