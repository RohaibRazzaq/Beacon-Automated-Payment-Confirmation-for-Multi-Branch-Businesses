# Day 5 Reliability & Reconciliation Adversarial Verification Report

**Date:** 2026-11-29 (Asia/Karachi)  
**Module / Milestone:** Day 5 — Concurrency, Out-of-Order Events, Ambiguous QR Creation Recovery, Bounded DB-Backed Worker Retries & Exhaustion, SSE Reconnect, Disagreement Logging, and 24-Transaction Multi-Branch Stress Run  
**Verification Mode:** **Simulated Payments** (`provider_key="mock"`, `provider_mode="simulated"`).  
**Database Schema Impact:** **No database schema changes or migrations required** (`alembic current` verified at `0002_mock_provider_ledger (head)`).

---

## 1. Verification Commands Executed

All commands below were executed after all Day 5 implementation and test edits:

1. **Offline Unit Test Suite (Inside Sandbox):**
   - `.\.venv\Scripts\pytest.exe -m unit -v` -> **17 passed, 30 deselected** in `1.78s` (exit code `0`).
2. **Full Adversarial Test Suite (Days 1–5 against `beacon_test` PostgreSQL):**
   - `.\.venv\Scripts\pytest.exe -v` -> **47 passed, 0 failed, 0 skipped** in `72.13s` (exit code `0`, `timeout=20.0s` thread mode + PostgreSQL `connect_timeout=3`, `lock_timeout=5000ms`, `statement_timeout=10000ms`).
3. **Recorded 24-Transaction Multi-Branch Verification Run (`beacon_test` PostgreSQL):**
   - `.\.venv\Scripts\python.exe scripts\run_day5_verification.py` -> **exit code `0`** (`24` transactions: `12` in `BR-01`, `12` in `BR-02`; `BR-01` Paid = `PKR 17,500.50`, `BR-02` Paid = `PKR 19,651.00`, Grand Paid Total = `PKR 37,151.50`, balance drift = **`PKR 0.00`**; `6` disagreements durably logged).
4. **Standalone Reconciliation Worker CLI Verification (`beacon` dev database):**
   - `.\.venv\Scripts\python.exe scripts\run_reconciliation_worker.py --once` -> **exit code `0`** (reclaimed `0` stale tasks, enqueued `2` pending tasks, processed `2` tasks, requeued `2` with bounded backoff).
5. **Alembic Schema Head Verification:**
   - `.\.venv\Scripts\alembic.exe current` -> `0002_mock_provider_ledger (head)` (exit code `0`).

---

## 2. Day 5 Adversarial Test Matrix (`tests/test_day5_reliability_and_reconciliation.py` — 9 New Tests)

*(Plus all 38 Day 1–4 tests — **47/47 passing**.)*

| ID | Test Function | Adversarial / Failure Scenario | Expected Outcome | Observed Result |
| :--- | :--- | :--- | :--- | :--- |
| U5-01 | `test_backoff_calculation_is_bounded_and_monotonic` | Exponential retry delays across attempts 1–7 (`base=5, max=60`) plus zero/non-positive guard inputs | Produces `[5, 10, 20, 40, 60, 60, 60]` and clamps invalid zero inputs to `1` | **PASS** |
| U5-02 | `test_apply_creation_reconciliation_guards_existing_qr_and_statuses` | Attempt `apply_creation_reconciliation` on `review_required` without QR (`CREATED`/`REJECTED`) vs `review_required` that already owns `MOCKQR-EXISTING` vs `paid`/`pending`/`expired` | Cleanly resolves missing-QR sales to `PENDING`/`CREATION_FAILED`; raises `SaleTransitionError` whenever a QR ID already exists or status is non-creation | **PASS** |
| I5-01 | `test_concurrent_webhooks_same_sale_and_reused_payment_id_preserve_invariants` | `ThreadPoolExecutor` + `threading.Barrier` firing 6 simultaneous webhooks (2 identical `EVT-BURST-DUP-1`, 1 distinct `EVT-BURST-DUP-2` same `payment_id`, `pending`, `failed`, conflicting `payment_id`) against 1 sale; plus 2 simultaneous webhooks sharing `MOCKPAY-SHARED-RACE` across 2 sales | Exactly 1 `processed`, `duplicate_ignored` honored, sale ends `paid` with original `MOCKPAY-BURST-A`; cross-sale race yields `[paid, review_required]` with 0 crashes/deadlocks | **PASS** |
| I5-02 | `test_out_of_order_events_cannot_overwrite_paid_and_preserve_audit_log` | Deliver `payment.paid` first, followed by `payment.pending`, `payment.failed`, `payment.expired`, and conflicting `MOCKPAY-OOO-LATE-OTHER` | Sale remains `paid` with original `MOCKPAY-OOO-1` (`pk` evidence intact); all 5 events retained in `payment_events` | **PASS** |
| I5-03 | `test_ambiguous_qr_creation_reconciles_existing_provider_qr_before_retrying` | (A) Provider writes `MockProviderTransaction` then raises `TimeoutError`; (B) provider raises `TimeoutError` before writing ledger; (C) provider persists QR and silently settles `paid` before recovery | (A) Recovers `pending` via status lookup with **0** extra `create_dynamic_qr` calls; (B) checks status (`found=False`), retries using original `idempotency_key` -> `pending`; (C) recovers QR and settles `paid` | **PASS** |
| I5-04 | `test_worker_restart_stale_task_recovery_and_bounded_exhaustion` | Simulated crashed worker (`status='running'`, 5 min stale) reclaimed and completed; repeated `TimeoutError` across `max_attempts=3` | Stale task resets to `queued` and recovers silent payment (`completed`); timeout loop schedules exponential backoff on attempts 1–2 and terminates in `exhausted` at attempt 3 | **PASS** |
| I5-05 | `test_provider_disagreements_are_recorded_without_overwriting_paid` | Paid sale mutated at provider to `failed`; pending sale mutated at provider to `expired` | Paid sale stays `paid`, disagreement recorded in `payment_events` (`status_lookup.disagreement`, `flagged_review`) and `disagreements` output; pending sale transitions to `expired` | **PASS** |
| I5-06 | `test_cashier_sse_reconnect_recovers_state_after_disconnect_and_worker_recovery` | Live ephemeral `uvicorn.Server` SSE stream receives `pending`, disconnects, silent payment recovered by worker while disconnected, cashier reconnects stream (5s timeout) | Reconnected SSE stream immediately delivers authoritative `paid` frame (`MOCKPAY-RECONN-D5`, `is_terminal=true`) | **PASS** |
| I5-07 | `test_admin_reconciliation_sweep_endpoints_enforce_rbac_and_csrf` | Unauthenticated (`401`/`303`), cashier (`403`), admin bad CSRF (`403`), admin valid CSRF on `/admin/reconcile-sweep`, followed by JSON `/dashboard/reconcile-outstanding` | Enforces strict RBAC & CSRF; HTML sweep recovers silent payment (`Recovered paid: 1`); repeat JSON sweep reports `recovered_paid=0` without double counting | **PASS** |

---

## 3. Recorded 24-Transaction Multi-Branch Run (`scripts/run_day5_verification.py`)

- **Branch Totals Verified Against `/dashboard/summary`:**
  - `BR-01` (Gulberg Branch): **PKR 17,500.50** (`1,750,050` minor, `9` paid, `1` pending, `1` expired, `1` review_required)
  - `BR-02` (DHA Branch): **PKR 19,651.00** (`1,965,100` minor, `9` paid, `0` pending, `0` expired, `3` review_required)
  - **Grand Paid Total:** **PKR 37,151.50** (`3,715,150` minor across `18` confirmed payments out of `24` sales) — **Balance Drift: `PKR 0.00`**
- **Security & Access Probes Passed During Same Run:** Invalid webhook HMAC signature (`401`), unknown sale reference (`200 unmatched`), cross-branch cashier lookup (`403`), cashier calling `/dashboard/reconcile-outstanding` (`403`).

| TX | Branch | Scenario | Amount | Reference | Final Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| TX-01 | BR-01 | Normal Paid (Equal Amt A) | PKR 2,000.00 | `BCN-BR-01-261129-D96A72BD` | `paid` |
| TX-02 | BR-02 | Normal Paid (Equal Amt B) | PKR 2,000.00 | `BCN-BR-02-261129-D2E59423` | `paid` |
| TX-03 | BR-01 | Normal Paid | PKR 1,250.50 | `BCN-BR-01-261129-A022AD48` | `paid` |
| TX-04 | BR-02 | Normal Paid | PKR 1,800.00 | `BCN-BR-02-261129-FEFF6AE8` | `paid` |
| TX-05 | BR-01 | Normal Paid | PKR 3,500.00 | `BCN-BR-01-261129-DDE7B472` | `paid` |
| TX-06 | BR-02 | Normal Paid | PKR 4,200.75 | `BCN-BR-02-261129-3D873706` | `paid` |
| TX-07 | BR-01 | Normal Paid | PKR 950.00 | `BCN-BR-01-261129-F65C5749` | `paid` |
| TX-08 | BR-02 | Normal Paid | PKR 600.25 | `BCN-BR-02-261129-9D82B647` | `paid` |
| TX-09 | BR-01 | Duplicate Event ID Replay | PKR 1,500.00 | `BCN-BR-01-261129-B378A295` | `paid` |
| TX-10 | BR-02 | Duplicate Payment ID Same Sale | PKR 2,750.00 | `BCN-BR-02-261129-26A2F67C` | `paid` |
| TX-11 | BR-01 | Out-of-Order Pending/Failed/Expired | PKR 2,100.00 | `BCN-BR-01-261129-E562DB88` | `paid` |
| TX-12 | BR-02 | Out-of-Order Conflicting Payment ID | PKR 1,900.00 | `BCN-BR-02-261129-76FC0E0D` | `paid` |
| TX-13 | BR-01 | Dropped Webhook Recovered by Worker | PKR 3,100.00 | `BCN-BR-01-261129-42CE1AE5` | `paid` |
| TX-14 | BR-02 | Dropped Webhook Recovered by Worker | PKR 2,450.00 | `BCN-BR-02-261129-B4C32254` | `paid` |
| TX-15 | BR-01 | Local & Provider Expiry | PKR 800.00 | `BCN-BR-01-261129-8D668883` | `expired` |
| TX-16 | BR-02 | Late Paid After Local Expiry | PKR 1,100.00 | `BCN-BR-02-261129-05BF9670` | `review_required` |
| TX-17 | BR-01 | Amount Mismatch (1500 vs 2000) | PKR 2,000.00 | `BCN-BR-01-261129-BE10AEEF` | `review_required` |
| TX-18 | BR-02 | Currency Mismatch (ZAR vs PKR) | PKR 2,200.00 | `BCN-BR-02-261129-AB45ED31` | `review_required` |
| TX-19 | BR-01 | Original Payment Before Replay | PKR 1,400.00 | `BCN-BR-01-261129-23CC200E` | `paid` |
| TX-20 | BR-02 | Cross-Sale Duplicate Payment ID Blocked | PKR 1,400.00 | `BCN-BR-02-261129-E7FA3482` | `review_required` |
| TX-21 | BR-01 | Ambiguous Creation Recovered + Paid | PKR 1,700.00 | `BCN-BR-01-261129-70FF8C70` | `paid` |
| TX-22 | BR-02 | Ambiguous Creation Recovered + Paid | PKR 2,300.00 | `BCN-BR-02-261129-C3E9F34A` | `paid` |
| TX-23 | BR-01 | Pending vs Provider Failed Disagreement | PKR 900.00 | `BCN-BR-01-261129-73B21780` | `pending` |
| TX-24 | BR-02 | Paid Protected Against Provider Failed Disagreement | PKR 1,650.00 | `BCN-BR-02-261129-F1BA3705` | `paid` |

---

## 4. Recorded Disagreements / Mismatches Observed During Sweep

During the `/dashboard/reconcile-outstanding` sweep in `scripts/run_day5_verification.py`, `6` provider disagreements were detected, surfaced in the sweep response, and persisted in `payment_events` (`status_lookup.disagreement` / `flagged_review`) without corrupting balances:

1. `BCN-BR-02-261129-F1BA3705` (`TX-24`, BR-02): `status`, `paid_at` — Beacon preserved `paid` while provider ledger returned `failed`.
2. `BCN-BR-02-261129-05BF9670` (`TX-16`, BR-02): `status`, `provider_payment_id`, `paid_at` — late confirmation after local expiry flagged `review_required`.
3. `BCN-BR-01-261129-BE10AEEF` (`TX-17`, BR-01): `amount`, `status`, `provider_payment_id`, `paid_at` — provider paid `PKR 1,500.00` against `PKR 2,000.00` sale, flagged `review_required`.
4. `BCN-BR-02-261129-AB45ED31` (`TX-18`, BR-02): `currency`, `status`, `provider_payment_id`, `paid_at` — provider paid `ZAR` instead of `PKR`, flagged `review_required`.
5. `BCN-BR-02-261129-E7FA3482` (`TX-20`, BR-02): `status` — duplicate `MOCKPAY-D5-REPLAY` reuse blocked, sale kept in `review_required`.
6. `BCN-BR-01-261129-73B21780` (`TX-23`, BR-01): `status` — Beacon `pending` vs provider `failed` discrepancy recorded without altering counter totals.

---

## 5. Honest Coverage Scope & Open Dependencies

- **Verified Automatically:**
  - `17/17` offline unit tests and `47/47` full PostgreSQL unit + integration tests (`tests/test_day1_*.py` through `tests/test_day5_reliability_and_reconciliation.py`).
  - `24/24` multi-branch stress verification transactions (`BR-01` & `BR-02`) with exact `PKR 0.00` balance drift.
  - Standalone worker CLI execution (`scripts/run_reconciliation_worker.py --once`) and real ephemeral loopback SSE reconnect behavior.
- **Manual / Visual Checks Still Pending (Scheduled for Day 6 Rehearsal):**
  - Interactive browser rendering check of the Admin "Run Reconciliation Sweep" banner and Cashier ambiguous-creation recovery reload in Chrome (desktop & mobile viewports).
- **Open External Provider Dependency:**
  - Real PayFast Pakistan (`gopayfast.com` / `apps.net.pk`) / Safepay (`getsafepay.com`) sandbox credentials, official Raast P2M endpoint contracts, webhook signing specs, and HTTPS webhook tunnel verification remain pending until official sandbox documentation/access is obtained. `PayFastPakistanAdapter` remains safely blocked (`ProviderNotConfiguredError`) and the app explicitly displays `SIMULATED PAYMENTS`.
