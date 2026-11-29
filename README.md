# Beacon: Automated Payment Confirmation for Multi-Branch Businesses

Beacon confirms dynamic QR payments at the exact originating branch counter in real time and gives Head Office a unified, filtered view across every branch sharing one company settlement account—without holding funds, sharing bank credentials, or scraping SMS notifications.

> **Current Verification Mode:** **Simulated Payments (`SIMULATED PAYMENTS`)**  
> Beacon currently runs against its local `MockProviderAdapter` (`provider_key="mock"`, `provider_mode="simulated"`). Real **PayFast Pakistan** (`gopayfast.com` / `apps.net.pk`) and **Safepay** (`getsafepay.com`) sandbox credentials and official Raast P2M endpoint/signature docs remain pending, so real adapters stay safely blocked (`ProviderNotConfiguredError`) rather than guessing external contracts.

---

## 1. Key Capabilities

- **Branch-Isolated Counter Flow (`/cashier`):** Cashiers create PKR sales bound immutably to their branch and receive a high-contrast inline SVG QR with a unique `BCN-<branch>-...` reference, live countdown timer, actionable counter guidance, and real-time **Server-Sent Events (SSE)** updates.
- **Head-Office Control Center (`/admin` & `/dashboard/*`):** Real-time PKR totals and transaction history filterable by branch, cashier, `Asia/Karachi` (PKT) date, and lifecycle status (`paid`, `pending`, `expired`, `review_required`, `creation_failed`), plus unlimited branch creation.
- **Separate Simulated Provider Tool (`/simulator`):** Triggers real HMAC-SHA256 signed HTTP webhooks (`paid`, `paid_silent` dropped-webhook simulation, `pending`, `failed`, `expired`, wrong amount, invalid signature) into `/webhooks/mock`.
- **Reliability & Reconciliation Worker:** Handles concurrent webhooks safely (`SELECT ... FOR UPDATE` + PostgreSQL unique constraints), blocks out-of-order overwrites of `Paid`, recovers ambiguous QR creations by checking provider status before retrying, recovers dropped webhooks via bounded polling (`reconciliation_tasks` with exponential backoff and `exhausted` cap), and logs disagreements without altering paid totals.

---

## 2. Prerequisites

- **Docker Desktop** (for local PostgreSQL 16 via `docker-compose.yml`)
- **Python 3.11+** with dependencies installed in `.venv` (`pip install -r requirements.txt`)

---

## 3. Clean Setup & Safe Demo Reset Runbook

1. **Start local PostgreSQL (`beacon` and `beacon_test`):**
   ```powershell
   docker-compose up -d --wait
   ```
2. **Ensure `.env` exists** (copy `.env.example` to `.env` if first run; keep `APP_ENV=development`, `DEFAULT_PROVIDER_KEY=mock`, and real provider credentials blank for demo mode).
3. **Migrate and safely reset demo data:**
   ```powershell
   .\.venv\Scripts\python.exe scripts\reset_demo.py
   ```
   *Safety Guard:* `scripts/reset_demo.py` strictly refuses to run if `APP_ENV` is not local/dev/test, if the database host is non-local, if any PayFast PK/Safepay credentials are set, or if any merchant in the database uses `sandbox`/`live` mode.
4. **Start the Beacon web server:**
   ```powershell
   .\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
   ```
5. *(Optional)* **Run one bounded pass of the reconciliation worker CLI:**
   ```powershell
   .\.venv\Scripts\python.exe scripts\run_reconciliation_worker.py --once
   ```

### Demo Accounts (`Al Khan Bakery`, Password: `BeaconDemo123!`)
- **Head Office Admin:** `admin` &rarr; `http://127.0.0.1:8000/admin`
- **Gulberg Cashier (`BR-01`):** `cashier_gulberg` &rarr; `http://127.0.0.1:8000/cashier`
- **DHA Cashier (`BR-02`):** `cashier_dha` &rarr; `http://127.0.0.1:8000/cashier` *(open in Incognito/second profile)*
- **Simulator Tool:** `http://127.0.0.1:8000/simulator`

---

## 4. Verification & Rehearsal Commands

All automated database tests run strictly against the isolated `beacon_test` database and enforce a 20-second per-test thread timeout plus PostgreSQL lock/statement timeouts.

- **Offline Unit Tests:**
  ```powershell
  .\.venv\Scripts\pytest.exe -m unit -v
  ```
- **Full Adversarial Test Suite (PostgreSQL `beacon_test`):**
  ```powershell
  .\.venv\Scripts\pytest.exe -v
  ```
- **Day 5 Recorded 24-Transaction Multi-Branch Stress Run:**
  ```powershell
  .\.venv\Scripts\python.exe scripts\run_day5_verification.py
  ```
- **Day 6 Two-Rehearsal Clean Reset Check:**
  ```powershell
  .\.venv\Scripts\python.exe scripts\run_day6_rehearsal.py
  ```

---

## 5. Results Summary & Pitch Materials

- **Verification Reports:**
  - [Day 1 Foundation Report](docs/reports/day1-foundation-test-cases-report.md)
  - [Day 2 Cashier Flow Report](docs/reports/day2-cashier-flow-test-cases-report.md)
  - [Day 3 Provider Integration & Feasibility](docs/reports/day3-provider-integration-test-cases-report.md) ([Provider Feasibility Notes](docs/provider-feasibility.md))
  - [Day 4 Dashboard & Access Report](docs/reports/day4-dashboard-access-test-cases-report.md)
  - [Day 5 Reliability & Reconciliation Report](docs/reports/day5-reliability-reconciliation-test-cases-report.md) *(24-tx run: `PKR 0.00` balance drift across `PKR 37,151.50` confirmed payments)*
  - [Day 6 Demo Readiness Report](docs/reports/day6-demo-rehearsal-test-cases-report.md)
- **Pitch & Video Prep:**
  - [45–60s Narration Script, Timed Captions & Choreography](docs/pitch/demo-script-and-captions.md)
  - [One-Slide Pilot Deck (HTML)](docs/pitch/pilot-one-slide.html) | [Text Summary](docs/pitch/pilot-one-slide.md)
