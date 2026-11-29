# Day 6 Demo Readiness, Safety Reset & Rehearsal Verification Report

**Date:** 2026-11-29 (Asia/Karachi)  
**Module / Milestone:** Day 6 — UI/QR Polish, Loading & Retry Guidance, Safe Demo Reset Script, Two Consecutive Rehearsals, Narration/Captions, One-Slide Pilot Asset, and README Runbook  
**Verification Mode:** **Simulated Payments** (`provider_key="mock"`, `provider_mode="simulated"`).  
**Database Schema Impact:** **No database schema changes or migrations required** (`alembic current` verified at `0002_mock_provider_ledger (head)`).

---

## 1. Verification Commands Executed

All commands below were executed after all Day 6 code, template, script, and test edits:

1. **Offline Unit Test Suite (Inside Sandbox):**
   - `.\.venv\Scripts\pytest.exe -m unit -v` -> **19 passed, 34 deselected** in `1.46s` (exit code `0`).
2. **Full Adversarial Test Suite (Days 1–6 against `beacon_test` PostgreSQL):**
   - `.\.venv\Scripts\pytest.exe -v` -> **53 passed, 0 failed, 0 skipped** in `77.26s` (exit code `0`, `timeout=20.0s` thread mode + PostgreSQL `connect_timeout=3`, `lock_timeout=5000ms`, `statement_timeout=10000ms`).
3. **Standalone Two-Rehearsal Runner (`beacon_test` PostgreSQL via Live Ephemeral `uvicorn.Server`):**
   - `.\.venv\Scripts\python.exe scripts\run_day6_rehearsal.py` -> **exit code `0`**:
     - `Rehearsal 1 PASS | BR-01=BCN-BR-01-261129-D8F743A5 | BR-02=BCN-BR-02-261129-6BF9B084 | Total=PKR 4,000.00 | Filtered BR-01=PKR 2,000.00 | Mode=SIMULATED`
     - `Rehearsal 2 PASS | BR-01=BCN-BR-01-261129-2CC49110 | BR-02=BCN-BR-02-261129-7BC161B5 | Total=PKR 4,000.00 | Filtered BR-01=PKR 2,000.00 | Mode=SIMULATED`
4. **Local Development Demo Reset (`beacon` database):**
   - `.\.venv\Scripts\python.exe scripts\reset_demo.py` -> **exit code `0`** (`merchants=1 branches=2 users=3 sales_after_reset=0`, mode=`SIMULATED PAYMENTS`).
5. **Alembic Schema Head Verification:**
   - `.\.venv\Scripts\alembic.exe current` -> `0002_mock_provider_ledger (head)` (exit code `0`).

---

## 2. Day 6 Adversarial Test Matrix (`tests/test_day6_demo_readiness.py` — 6 New Tests)

*(Plus all 47 Day 1–5 tests — **53/53 passing**.)*

| ID | Test Function | Adversarial / Readiness Scenario | Expected Outcome | Observed Result |
| :--- | :--- | :--- | :--- | :--- |
| U6-01 | `test_qr_svg_has_high_contrast_and_quiet_zone` | Render simulated Raast QR payload with updated `render_qr_svg_inline` | Outputs inline `<svg>` with `scale(7)`, `#fff` background, `#000` dark modules, and 4-module quiet zone (`M4 4.5`) | **PASS** |
| U6-02 | `test_demo_reset_refuses_production_staging_remote_db_and_real_provider_keys` | Invoke `validate_demo_reset_safety` against `production`/`staging`/`sandbox`/`live`/empty envs, remote host (`prod-db.internal`), hostless SQLite URL, non-mock `default_provider_key`, and populated `payfast_pk_*` / `safepay_*` fields | Rejects every unsafe configuration with `DemoResetSafetyError`; accepts strictly local simulated dev setup | **PASS** |
| I6-01 | `test_demo_reset_refuses_sandbox_or_live_merchant_without_deleting_data` | Flip seeded merchant to `sandbox`/`live`/`payfast_pk` with an active `Sale` row present, then run `reset_demo_environment` | Raises `DemoResetSafetyError` BEFORE executing `TRUNCATE`, leaving the `Sale` row untouched | **PASS** |
| I6-02 | `test_demo_reset_wipes_simulated_sales_and_reseeds_idempotently` | Create simulated sale + `MockProviderTransaction` + `ReconciliationTask`, reset twice back-to-back | Wipes transactional rows cleanly (`sales_after_reset=0`), re-seeds `Al Khan Bakery` + `BR-01`/`BR-02` + 3 demo accounts, repeats idempotently | **PASS** |
| I6-03 | `test_ui_polish_guidance_loading_attributes_and_mode_badge_across_views` | Inspect `/login`, `/static/js/ui_feedback.js`, `/cashier`, `/cashier/sales/{id}` (`pending`, `expired`, `paid`), `/simulator`, and `/admin` | Confirms `SIMULATED PAYMENTS` badge, amount format hint, high-contrast QR hint, `Counter Guidance` / `Retry Guidance` / `Next Step`, `data-loading-text` attributes, and named simulator buttons intact | **PASS** |
| I6-04 | `test_two_consecutive_demo_rehearsals_succeed_from_clean_reset` | Execute two consecutive full 3-user HTTP + SSE + simulator + reconciliation sweep rehearsals starting from `reset_demo_environment` | Both rehearsals cleanly confirm Gulberg `PKR 2,000.00` via live SSE, isolate DHA `PKR 2,000.00`, recover dropped webhook via `/admin/reconcile-sweep`, and reconcile `PKR 4,000.00` total (`PKR 2,000.00` filtered) | **PASS** |

---

## 3. Bugs Discovered & Fixed During Day 6 Verification

- **Idle-in-transaction lock during back-to-back reset (`test_two_consecutive_demo_rehearsals_succeed_from_clean_reset`):** `lock_timeout=5000` surfaced a clean `LockNotAvailable` failure when a test session ran `seed_demo_data` and retained an implicit `ACCESS SHARE` transaction lock across the trailing `COUNT` queries. Fixed by calling `db.rollback()` at the end of `seed_demo_data` (`scripts/seed_demo.py`) and after `validate_demo_reset_safety` (`scripts/reset_demo.py`), plus closing the setup `db_session` before spawning live rehearsal connections. After the fix, all 53 tests and both standalone rehearsals passed cleanly.

---

## 4. Honest Coverage Scope & Manual Day 7 Readiness

- **Verified Automatically:**
  - `19/19` offline unit tests (`1.46s`) and `53/53` full PostgreSQL unit + integration tests (`77.26s`).
  - Two consecutive clean-reset HTTP + live SSE + simulator + reconciliation sweep rehearsals (`scripts/run_day6_rehearsal.py`, exit `0`) and clean local `beacon` dev DB reset (`scripts/reset_demo.py`, exit `0`).
  - Shared `ui_feedback.js` loading state script delivery (`200`) and presence across login, cashier, and admin forms without disabling named simulator `action` buttons.
- **Manual / Visual Verification Pending for Day 7 Recording:**
  - Live interactive screen capture and visual inspection in Chrome across the 3 browser windows (`/cashier` Gulberg, `/cashier` DHA Incognito, `/admin` + `/simulator`) plus `docs/pitch/pilot-one-slide.html`, audio narration timing (`45–60s`), and MP4 playback check during **Day 7**.
- **Open External Provider Dependency:**
  - Real PayFast Pakistan (`gopayfast.com` / `apps.net.pk`) and Safepay (`getsafepay.com`) sandbox credentials and official Raast P2M API/webhook documentation remain pending. Narration, captions, pitch slide, and README explicitly reflect **Simulated Payments** mode behind a pluggable adapter.
