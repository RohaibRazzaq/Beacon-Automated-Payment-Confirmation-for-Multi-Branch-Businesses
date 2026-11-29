# Day 3 Provider Ledger, Status Lookup & PayFast Adapter Skeleton Verification Report

**Date:** 2026-11-29 (Asia/Karachi)  
**Module / Milestone:** Day 3 (Option A) — Simulated Provider Ledger (`mock_provider_transactions`), 2-Step Token + QR Flow, Authoritative `get_payment_status`, Dropped-Webhook Recovery, 6-Field Comparison & Plug-and-Play PayFast Pakistan Adapter Skeleton  
**Verification Mode:** **Simulated Payments** (`provider_key="mock"`, `provider_mode="simulated"`). Real PayFast Pakistan & Safepay sandbox credentials/docs remain an **open milestone**.

---

## 1. Environment, Schema Migration & Verification Commands Executed

All commands below were executed after the final Day 3 code and test edits:

1. **Database Migration (`0002_mock_provider_ledger`):**
   - `.venv\Scripts\alembic.exe upgrade head` -> `Running upgrade 0001_initial_schema -> 0002_mock_provider_ledger, Add simulated provider ledger table for Day 3 status lookup.` (exit code `0`)
   - `.venv\Scripts\alembic.exe current` -> `0002_mock_provider_ledger (head)` (exit code `0`)
   - **Schema Alert:** Adds new PostgreSQL table `mock_provider_transactions` (`amount_minor > 0`, `status IN ('pending', 'paid', 'failed', 'expired')`, unique `sale_reference`, unique `provider_qr_id`, partial unique index `uq_mock_provider_tx_payment_id`). Any existing local/deployed database needs `alembic upgrade head`.
2. **Offline Unit Test Suite (Inside Sandbox):**
   - `.venv\Scripts\pytest.exe -m unit -v` -> **14 passed, 18 deselected** in `0.40s` (exit code `0`).
3. **Full Adversarial Test Suite (Day 1 + Day 2 + Day 3 against `beacon_test` PostgreSQL):**
   - `.venv\Scripts\pytest.exe -v` -> **32 passed, 0 failed, 0 skipped** in `17.61s` (exit code `0`, `timeout=20s` thread mode + PostgreSQL connect/lock/statement timeouts active).

---

## 2. Day 3 Adversarial Test Matrix (`tests/test_day3_provider_integration.py` — 6 New Tests)

*(Plus all 26 Day 1 & Day 2 tests — 32/32 passing.)*

| ID | Test Function | Scenario / Adversarial Input | Expected Outcome | Observed Result |
| :--- | :--- | :--- | :--- | :--- |
| U3-01 | `test_payfast_pk_adapter_rejects_south_africa_url_and_unverified_calls` | Configure `PAYFAST_PK_BASE_URL` with South Africa `sandbox.payfast.co.za`; then configure synthetic PK URL and call all 4 `ProviderAdapter` methods | `payfast.co.za` URL explicitly rejected by `validate_configuration()` and `get_provider_adapter("payfast_pk")`; unverified operational methods raise `ProviderNotConfiguredError` | **PASS** |
| U3-02 | `test_mock_adapter_emits_simulated_session_token_without_breaking_qr_format` | Call `MockProviderAdapter.create_dynamic_qr` offline (`db=None`) | Emits `SIMTOK-*` simulated session token in `raw_response` while preserving exact `BEACON-SIMULATED-RAAST\|REF=...` payload | **PASS** |
| I3-01 | `test_mock_provider_ledger_persists_qr_and_status_lookup_matches_all_six_fields` | Create PKR 2,000.00 sale -> inspect `mock_provider_transactions` & `/simulator` token -> pay via simulator -> call `POST /api/sales/{id}/reconcile` | Ledger persists `SIMTOK-*`, `provider_qr_id`, `BR-01`; reconciliation confirms `reconciled_action="matched"`, `mismatches=[]`, and all 6 comparisons (`branch`, `amount`, `currency`, `status`, `provider_payment_id`, `paid_at`) `matches=True` | **PASS** |
| I3-02 | `test_dropped_webhook_recovered_via_provider_status_lookup_and_cashier_button` | Trigger `paid_silent` in `/simulator` (updates provider ledger without calling `/webhooks/mock`) -> assert sale stays `pending` -> click `POST /cashier/sales/{id}/reconcile` ("Check Status With Provider") -> re-check via API | Dropped webhook leaves Beacon `pending`; cashier reconcile recovers `paid` (`MOCKPAY-SILENT-350`), renders `"Beacon vs Provider Comparison"` & `"All Fields Match"`; second reconcile is idempotent (`"matched"`) | **PASS** |
| I3-03 | `test_status_lookup_enforces_amount_mismatch_duplicate_payment_id_and_late_expiry` | Provider ledger reports wrong amount (`150000` vs `200000`), duplicate `provider_payment_id` already applied to another sale, and `paid` after local `expires_at` passed | All 3 cases route safely to `review_required` (`reconciled_action="flagged_review"`); amount & status mismatches explicitly surfaced | **PASS** |
| I3-04 | `test_reconcile_endpoint_enforces_branch_and_merchant_permissions` | Unauthenticated user, cross-branch cashier (`cashier_dha`), same-merchant admin (`admin`), and another merchant's admin (`other_admin`) hit reconcile API & cashier form | Unauthenticated gets `401` API / `303` HTML; cross-branch cashier gets `403` on both; same-merchant admin gets `200` on API & `403` on cashier HTML; cross-merchant admin gets `403` | **PASS** |

---

## 3. Honest Coverage Scope & Open Sandbox Milestone

- **Verified Automatically (Day 1 + Day 2 + Day 3):**
  - `14/14` offline unit tests (`0.40s`) and `32/32` full PostgreSQL integration + unit tests (`17.61s`).
- **Pending Manual / External Dependencies:**
  - Interactive browser click-through of **"Paid (Drop Webhook)"** -> **"Check Status With Provider"** -> **Beacon vs Provider Comparison** table in Chrome.
  - Real **PayFast Pakistan** (`gopayfast.com`) or **Safepay** (`getsafepay.com`) sandbox integration remains an **open milestone** until official Raast P2M API documentation and sandbox credentials are obtained. All demos continue displaying the **`SIMULATED PAYMENTS`** badge.

---

## 4. Day 3 Exit Evidence Checklist

- [x] Durable simulated provider ledger (`mock_provider_transactions`) records PayFast-style 2-step session token (`SIMTOK-*`), dynamic QR, branch, amount, currency, and authoritative provider payment state.
- [x] Authoritative `get_payment_status` lookup recovers dropped/missing webhooks and preserves all safety invariants (amount/currency mismatches, cross-sale payment ID reuse, and late payment after local QR expiry).
- [x] Cashier detail screen and JSON API expose on-demand reconciliation with a 6-field Beacon-vs-Provider comparison table (`branch`, `amount`, `currency`, `status`, `provider_payment_id`, `paid_at`).
- [x] Separate `/simulator` supports `Paid (Drop Webhook)` (`paid_silent`) alongside instant webhook triggers.
- [x] Plug-and-play `PayFastPakistanAdapter` skeleton blocks unverified calls and explicitly rejects South African `payfast.co.za` URLs.
- [x] Open real sandbox dependency clearly documented in `docs/provider-feasibility.md` and `SIMULATED PAYMENTS` badge retained.
