# Day 4 Head-Office Dashboard, Filtered Totals & Access Boundaries Verification Report

**Date:** 2026-11-29 (Asia/Karachi)  
**Module / Milestone:** Day 4 — Head-Office KPI Totals, Branch/Cashier/PKT-Date/Status Filters, Server-Side Role/Branch/Merchant Access Boundaries, and Mobile/Tablet UI Polish  
**Verification Mode:** **Simulated Payments** (`provider_key="mock"`, `provider_mode="simulated"`).

---

## 1. Verification Commands Executed

All commands below were executed after all Day 4 code and test edits:

1. **Offline Unit Test Suite (Inside Sandbox):**
   - `.venv\Scripts\pytest.exe -m unit -v` -> **15 passed, 23 deselected** in `1.42s` (exit code `0`).
2. **Full Adversarial Test Suite (Day 1 + Day 2 + Day 3 + Day 4 against `beacon_test` PostgreSQL):**
   - `.venv\Scripts\pytest.exe -v` -> **38 passed, 0 failed, 0 skipped** in `34.89s` (exit code `0`, `timeout=20s` thread mode + PostgreSQL connect/lock/statement timeouts active).

---

## 2. Day 4 Adversarial Test Matrix (`tests/test_day4_dashboard_and_access.py` — 6 New Tests)

*(Plus all 32 Day 1–3 tests — 38/38 passing.)*

| ID | Test Function | Scenario / Adversarial Input | Expected Outcome | Observed Result |
| :--- | :--- | :--- | :--- | :--- |
| U4-01 | `test_dashboard_filter_parsing_validation_unit` | Empty/whitespace filters, valid UUIDs + `"2026-11-29"` + `"PAID"`, vs bad UUIDs, impossible dates (`"2026-13-40"`, `"29-11-2026"`), and unsupported status (`"refunded"`) | Valid inputs normalize cleanly (`None` for empty, lowercase status); invalid inputs raise `DashboardFilterError` | **PASS** |
| I4-01 | `test_head_office_dashboard_filtered_totals_and_simultaneous_equal_amount_branches` | Add 3rd branch `BR-03`; create simultaneous `PKR 2,000.00` sales at `BR-01` & `BR-02` plus `PKR 1,500` paid (`BR-01`), `PKR 3,000` mismatch (`review_required`), and `PKR 500` expired (`BR-02`); test unfiltered vs `branch_id`, `cashier_id`, `status=paid`, `status=expired` on JSON API & `/admin` HTML | Unfiltered paid total = `PKR 3,500.00` (`paid=2`, `pending=1`, `expired=1`, `review_required=1`, `total=5`, `3` branch rows); every filter updates totals, branch breakdown, and transaction list consistently | **PASS** |
| I4-02 | `test_dashboard_pkt_date_boundary_filter_across_utc_midnight` | Two paid sales both on UTC `2026-11-28`: `18:30Z` (`23:30 PKT` Nov 28, `PKR 1,000.00`) vs `20:00Z` (`01:00 PKT` Nov 29, `PKR 2,500.00`) | `?date=2026-11-28` returns `PKR 1,000.00`; `?date=2026-11-29` returns `PKR 2,500.00` and lists only the `01:00 PKT` sale | **PASS** |
| I4-03 | `test_dashboard_sweeps_expired_sales_automatically_before_counting` | Create pending sale with `expires_at` 5 minutes in the past -> call `GET /dashboard/summary` | Auto-sweeps overdue pending sale to `expired` before counting (`pending_count=0`, `expired_count=1`) | **PASS** |
| I4-04 | `test_server_side_access_boundaries_across_roles_branches_and_merchants` | Unauthenticated requests; cashier hitting `/admin`, `/dashboard/*`, `/admin/sales/{id}/reconcile`; admin hitting `/api/sales` & `/cashier/sales`; second merchant `Karachi Sweets` (`PKR 9,999.00`); cross-merchant filter tampering (`?branch_id=`, `?cashier_id=`), cross-merchant reconcile, and malformed query filters | Unauthenticated gets `401`/`303`; cross-role gets `403`; zero cross-merchant data leakage; cross-merchant branch/cashier/sale access returns `403`; bad date/status returns `400` | **PASS** |
| I4-05 | `test_admin_dashboard_on_demand_reconcile_recovers_dropped_webhook` | Trigger `paid_silent` on Gulberg `PKR 2,000.00` sale -> admin loads `/admin` (`PKR 0.00`) -> bad CSRF on `/admin/sales/{id}/reconcile` -> valid CSRF | Bad CSRF returns `403`; valid CSRF recovers `paid` (`MOCKPAY-ADM-REC-1`), displays `recovered_paid`, and updates Paid Total to `PKR 2,000.00` | **PASS** |

---

## 3. Honest Coverage Scope & Manual Checks

- **Verified Automatically (Day 1 + Day 2 + Day 3 + Day 4):**
  - `15/15` offline unit tests (`1.42s`) and `38/38` full PostgreSQL unit + integration tests (`34.89s`).
  - Server-side merchant, branch, role, and CSRF enforcement across `/admin`, `/dashboard/summary`, `/dashboard/transactions`, `/cashier`, `/api/sales/*`, and `/cashier/sales/*/stream`.
- **Not Yet Verified Manually / Deferred to Days 5–6:**
  - Interactive visual rendering check in Chrome desktop, tablet, and phone viewports (CSS rules, 48px touch targets, non-color `✓`/`◷`/`✕`/`⚠`/`!` status icon prefixes, and responsive grids were added and tested structurally, not yet manually inspected on a phone/tablet screen).
  - Day 5 reliability worker (bounded retry queue execution, simulated timeouts/outages, and 20-transaction stress run across both branches).

---

## 4. Day 4 Exit Evidence Checklist

- [x] Head-office summary totals (`GET /dashboard/summary`, `GET /admin`) and transaction history (`GET /dashboard/transactions`, `GET /admin`) support branch, cashier, Asia/Karachi date, and status filters, with totals always matching active filters.
- [x] Simultaneous equal-amount sales (`PKR 2,000.00`) across Gulberg (`BR-01`) and DHA (`BR-02`) remain strictly isolated per cashier while aggregating accurately at head office.
- [x] Server-side merchant, branch, and role boundaries enforced across sale creation, lookup, SSE stream, reconciliation, and dashboard queries.
- [x] Cashier and head-office views include phone/tablet responsive layout rules (`<=640px` / `<=900px`) and accessible text + symbol + color status badges (`✓`, `◷`, `✕`, `⚠`, `!`).
