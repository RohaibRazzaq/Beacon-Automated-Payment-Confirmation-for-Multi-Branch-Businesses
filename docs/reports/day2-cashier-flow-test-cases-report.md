# Day 2 Simulated Cashier Flow Adversarial Test Cases & Verification Report

**Date:** 2026-11-29 (Asia/Karachi)  
**Module / Milestone:** Day 2 — Simulated Cashier Flow, Idempotent Sale & QR Creation, Separate Simulator Controls, Durable Webhook Ingestion & Live SSE Stream  
**Verification Mode:** Simulated Payments (`provider_key="mock"`, `provider_mode="simulated"` — mimicking PayFast Pakistan's Raast P2M conceptual flow; real PayFast Pakistan & Safepay sandbox credentials pending)

---

## 1. Environment & Verification Commands Executed

All commands below were executed after all Day 2 code and test edits:

1. **Pure-Python QR Dependency Installation:**
   - `.venv\Scripts\pip.exe install segno` -> `Successfully installed segno-1.6.6` (frozen to `requirements.txt`).
2. **Full Automated Test Suite (Day 1 + Day 2 against Docker PostgreSQL `beacon_test`):**
   - `.venv\Scripts\pytest.exe -v` -> **26 passed, 0 failed, 0 skipped** in `24.68s` (`17` Day 1 tests + `9` Day 2 tests, with `timeout=20s`, `timeout_method=thread`, and PostgreSQL connect/lock/statement timeouts active).
3. **Standalone Live Uvicorn Process Restart Proof (against seeded Docker PostgreSQL `beacon`):**
   - Started `uvicorn` #1 (`app.main:app` on `127.0.0.1:8000`), logged in as `cashier_gulberg` (`BR-01`) and `cashier_dha` (`BR-02`), created two equal **PKR 2,000.00** sales (`amount_minor=200000`), sent signed `POST /webhooks/mock` `payment.paid` for Gulberg ONLY, stopped `uvicorn` #1, started fresh `uvicorn` #2 on `127.0.0.1:8000`, and verified persistence:
     - `UVICORN_1_HEALTHY=True`
     - `BEFORE_RESTART_GULBERG=paid|MOCKPAY-LIVE-CDBBB9A3`
     - `BEFORE_RESTART_DHA=pending`
     - `UVICORN_1_STOPPED=True`
     - `UVICORN_2_HEALTHY=True`
     - `AFTER_RESTART_GULBERG=paid|MOCKPAY-LIVE-CDBBB9A3`
     - `AFTER_RESTART_DHA=pending`
     - Exit code `0`.

---

## 2. Day 2 Unit & Integration Adversarial Test Matrix (`tests/test_day2_cashier_flow.py`)

| ID | Test Function | Scenario / Adversarial Input | Expected Outcome | Observed Result |
| :--- | :--- | :--- | :--- | :--- |
| U2-01 | `test_pkr_amount_parsing_boundaries_and_invalid_inputs` | Valid strings (`"2000"`, `" 2,000.50 "`, `"0.01"`, `"10000000.00"`) vs empty, whitespace, `"abc"`, `"NaN"`, `"Infinity"`, `"-100"`, `"0"`, `"0.00"`, `"10.123"`, `"10000000.01"` | Valid inputs convert accurately to integer paisa via `Decimal`; all boundary/malformed inputs raise `SaleValidationError` | **PASS** |
| U2-02 | `test_event_broker_publishes_only_to_matching_sale_subscribers` | Concurrent subscriptions for `sale_a` and `sale_b`; publish to `sale_a`; unsubscribe `sale_a` and publish again | Only `sale_a` queue receives published update; `sale_b` remains empty; unsubscribed handle receives nothing | **PASS** |
| I2-01 | `test_cashier_sale_creation_idempotency_and_amount_conflict` | Invalid amount `"0"` (`POST /cashier/sales`), invalid CSRF, valid `"2,000.00"` sale creation (`303` to QR page with `<svg` and `SIMULATED QR`), replay `POST /api/sales` with identical `idempotency_key` & amount, replay same key with different amount (`150000`) | `"0"` returns `400`; bad CSRF returns `403`; valid creates QR page; same key + same amount replays `200` with identical `id`; same key + different amount returns `409` | **PASS** |
| I2-02 | `test_branch_isolation_simultaneous_equal_amount_sales_and_stream_auth` | `cashier_gulberg` (`BR-01`) and `cashier_dha` (`BR-02`) both create `PKR 2,000.00` sales; DHA tries `GET /cashier/sales/{gulberg_id}`, `/api/sales/{gulberg_id}`, and `/stream`; signed `payment.paid` webhook pays Gulberg's reference | Distinct IDs & `BCN-BR-01` / `BCN-BR-02` refs; cross-branch HTML/API/SSE return `403`; DHA's recent list hides Gulberg; Gulberg turns `paid` while equal-amount DHA remains `pending` | **PASS** |
| I2-03 | `test_webhook_signature_rejection_persists_audit_and_leaves_sale_pending` | Signed webhook with wrong secret + valid secret with `310s`-old timestamp | Both return HTTP `401`; 2 `PaymentEvent` audit rows saved with `signature_valid=False` and `rejected_signature`; sale remains `pending` | **PASS** |
| I2-04 | `test_webhook_idempotent_duplicate_event_and_post_paid_immutability` | Initial `payment.paid` (`PAY-IMM-UNIQUE`), exact duplicate `event_id`, late `pending`/`failed` events, conflicting second `provider_payment_id` on `sale1`, and reusing `PAY-IMM-UNIQUE` on `sale2` | Duplicate `event_id` -> `duplicate_ignored`; late `pending`/`failed` -> `ignored_duplicate` (`sale1` stays `paid`); conflicting ID -> `flagged_review`; reusing `PAY-IMM-UNIQUE` on `sale2` hits partial unique index and routes `sale2` to `review_required` | **PASS** |
| I2-05 | `test_webhook_amount_currency_mismatch_unknown_ref_and_late_paid_after_expiry` | Unknown reference `BCN-UNKNOWN-9999`, wrong amount (`150000` vs `200000`), wrong currency (`"ZAR"`), and `payment.paid` arriving after `expires_at` passed | Unknown ref -> `unmatched`; wrong amount, wrong currency, and late `paid` after local expiry all route cleanly to `review_required` | **PASS** |
| I2-06 | `test_separate_simulator_triggers_real_webhook_and_respects_prod_guard` | Open `/simulator`, trigger `invalid_signature` (`401`) and `paid` (`200`), then set `APP_ENV=production` and `provider_mode="sandbox"` | Simulator delivers real HTTP requests to `/webhooks/mock`; production env and non-simulated merchant modes both block `/simulator` and `/simulator/trigger` with `403` | **PASS** |
| I2-07 | `test_live_sse_stream_delivers_update_and_survives_app_restart` | Open real HTTP SSE stream (`_run_ephemeral_server` using `uvicorn.Server` + `httpx.AsyncClient`) with 5s bounded `_read_next_sse_data` reads, read `pending`, post signed `/webhooks/mock` while stream stays open, read live pushed `paid`, shut down server #1, start fresh app server #2, verify `/cashier/sales/{id}` and `/stream` | Live SSE delivers `["pending", "paid"]` cleanly; after full app restart (empty in-memory broker), HTML and reconnected SSE stream restore `paid` and `MOCKPAY-SSE-LIVE-1` directly from PostgreSQL | **PASS** |

---

## 3. Anti-Hang Hardening Verification (3 Proofs)

| Proof | Command | Purpose | Observed Result |
| :--- | :--- | :--- | :--- |
| Proof A (Offline Sandbox Unit Run) | `.venv\Scripts\pytest.exe -m unit -v` | Verify pure unit tests run inside sandbox without touching DB or Windows `asyncio` loopback sockets | **12 passed, 14 deselected** in `1.54s` |
| Proof B (Full Suite With Timeouts) | `.venv\Scripts\pytest.exe -v` | Verify all unit + PostgreSQL + ephemeral-socket SSE tests pass under `pytest-timeout` (`20s` thread) + DB `connect_timeout=3`, `lock_timeout=5000`, `statement_timeout=10000` | **26 passed, 0 failed, 0 skipped** in `24.68s` |
| Proof C (Deliberate Hang-Kill) | `.venv\Scripts\pytest.exe ...\test_timeout_proof.py --rootdir=... --timeout=2 -v` | Verify a deliberate `time.sleep(10)` hang is aborted at `2.0s` with a stack trace instead of hanging indefinitely | **PASS** — aborted cleanly at `2.0s` timeout printing exact line (`time.sleep(10)`) |

---

## 4. Honest Coverage Scope & Manual Checks

- **Verified Automatically (Day 1 + Day 2):**
  - `26/26` pytest tests passing (all Day 1 schema/auth/branch/adapter/lifecycle invariants + all Day 2 QR, idempotency, webhook, simulator, SSE live push, and app-restart recovery tests).
  - Real separate-process `uvicorn` stop/start persistence proof against PostgreSQL (`beacon` DB).
- **Not Yet Verified Manually / Deferred to Days 3–6:**
  - Interactive browser click-through and phone/tablet responsive visual review in Chrome (to verify SVG QR legibility, `EventSource` live DOM transitions in-browser, and mobile viewport polish).
  - Live PayFast Pakistan (`gopayfast.com`) or Safepay (`getsafepay.com`) sandbox webhooks — still pending provider credentials/docs per `docs/provider-feasibility.md`.
  - Head-office transaction filtering/totals dashboard and reconciliation worker polling loop (scheduled for Days 4–5).

---

## 5. Day 2 Exit Evidence Checklist

- [x] Cashier creates a PKR sale with a per-cashier idempotency key (`POST /cashier/sales` and `POST /api/sales`), preventing duplicate payment requests and rejecting amount conflicts (`409`).
- [x] Pure-Python inline SVG simulator QR (`BEACON-SIMULATED-RAAST|...`) displays with amount, unique reference, PKT expiry + countdown, and `SIMULATED QR` marker.
- [x] Separate `/simulator` console sends real signed HTTP webhooks into `POST /webhooks/mock` and is blocked in production or non-simulated modes.
- [x] Incoming webhooks are persisted to `payment_events` before acknowledgement and applied atomically under row lock (`SELECT ... FOR UPDATE`), protecting post-`Paid` immutability and cross-sale payment ID uniqueness.
- [x] Live SSE stream (`/cashier/sales/{id}/stream`) pushes status changes to only the authorized branch's cashier and restores state from PostgreSQL after full application restart, leaving equal-amount sales at another branch untouched.
