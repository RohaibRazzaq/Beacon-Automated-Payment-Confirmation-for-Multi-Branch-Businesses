# Day 1 Provider Feasibility Report

**Date:** November 29, 2026  
**Project:** Beacon — Automated Payment Confirmation for Multi-Branch Businesses  
**Preferred Provider:** PayFast Pakistan (`gopayfast.com` / `apps.net.pk`)  
**Documented Fallback:** Safepay (`getsafepay.com` / `dev.api.getsafepay.com/raastwire`)

---

## 1. Critical Clarification: PayFast South Africa vs PayFast Pakistan

During initial credential review on Day 1, the sandbox portal screenshot (`sandbox.payfast.co.za`, labeled *"A DPO Company"*, `Merchant ID: 10059358`, `ITNs`) was identified as **PayFast South Africa** (`payfast.co.za`), which processes South African Rand (`ZAR`) and uses an unrelated API/ITN contract.

- **Do NOT use `sandbox.payfast.co.za` credentials or PayFast South Africa documentation in Beacon.**
- **PayFast Pakistan** operates at **`gopayfast.com`** (backend portal domain `apps.net.pk`, operated by Avanza Premier Payment Services (Pvt) Ltd in Pakistan) and supports **PKR** and **Raast P2M**.

---

## 2. PayFast Pakistan (`gopayfast.com`) Feasibility Findings

### Verified Capabilities
- State Bank of Pakistan (SBP)-licensed Payment System Provider (PSP) and Raast Merchant Service Provider (MSP).
- Supports **Raast P2M** (Person-to-Merchant) including **Dynamic and Static EMVCo-compliant QR codes** and **Request to Pay (`RTP Now` / `RTP Later`)**.
- General PayFast Pakistan integration flow uses server-generated short-lived session tokens tied to a unique merchant order reference (`BASKET_ID`), amount (`TXNAMT`), and asynchronous server-to-server callbacks/notifications (alongside frontend return URLs).
- Conceptual Raast QR flow:
  1. Merchant backend creates a payment/QR request with a unique reference and PKR amount.
  2. Provider issues a dynamic EMVCo Raast QR payload.
  3. Customer scans with any Pakistani banking app or wallet and confirms with m-PIN/biometric.
  4. Raast clears instantly; PayFast dispatches an asynchronous server-to-server webhook/callback.
  5. Settlement to the merchant account follows the merchant agreement schedule (reported as next-business-day / T+1 in industry sources, subject to confirmation).

### Unverified / Missing Access (Must Be Confirmed Before Coding Real Adapter)
1. **No public self-serve Raast QR sandbox portal or open technical schema** was accessible online (`gopayfast.com` returned HTTP 403 to automated web retrieval and uses onboarding-managed UAT packets).
2. **Exact Raast Dynamic QR endpoint URL, auth headers/token flow, and JSON request/response field names** are not yet verified.
3. **Callback / webhook payload schema and signature verification method** (header name, HMAC algorithm or hash formula, secret/secured-key derivation, IP allowlist) are not yet verified.
4. **Payment status-inquiry endpoint** for missing-webhook reconciliation is not yet verified.
5. **Multi-branch arrangement under one merchant account** (how branch/counter identifiers travel in `BASKET_ID`, reference, or metadata fields, and whether a software partner can test/pilot without PSP licensing) is not yet confirmed.
6. **Settlement destination and timing** remain provider- and contract-dependent and must not be claimed as verified facts in pitch materials.

---

## 3. Safepay (`getsafepay.com`) Fallback Feasibility Findings

Safepay exposes **two distinct API surfaces** that must not be conflated:

### Surface A: Safepay Raastwire (Aggregator API)
- **Sandbox Base URL:** `https://dev.api.getsafepay.com/raastwire`
- **Production Base URL:** `https://api.getsafepay.com/raastwire`
- **Auth Header:** `X-SFPY-AGGREGATOR-SECRET-KEY: <secret_key>` (requires assigned `aggregator_id` and secret key).
- **Dynamic QR Endpoint:** `POST /v1/aggregators/{aggregator_id}/qrs` (`type: "DYNAMIC"`, UUID v4 `request_id`, `order_id`, `amount` in integer paisa, `aggregator_merchant_identifier`, `expiry_in_minutes`).
- **Webhook Registration & Verification:** `POST /v1/aggregators/{aggregator_id}/webhooks`. Delivery headers documented as `X-SFPY-EVENT-ID`, `X-SFPY-EVENT-TYPE`, `X-SFPY-AGGREGATOR-ID`, `X-SFPY-TIMESTAMP` (UTC RFC 3339), and `X-SFPY-SIGNATURE` (HMAC-SHA256 over `X-SFPY-TIMESTAMP + "." + raw_body`).
- **Pending Verification:** Whether Safepay issues Raastwire aggregator sandbox credentials to a non-licensed software partner for a prototype, exact sandbox QR payment simulation steps, and status-inquiry route details.

### Surface B: Safepay Merchant Sandbox (`https://sandbox.api.getsafepay.com`)
- Self-serve merchant sandbox registration is publicly available (`sandbox.api.getsafepay.com`).
- **Pending Verification:** Official API reference notes Raast enablement on merchant accounts requires contacting Safepay, and merchant order/checkout webhook contracts differ from Raastwire.

---

## 4. Selected Day 1 Strategy (Simulator Mimicking Real Flow)

Per the MVP Implementation Plan and owner direction:
- Keep all provider logic strictly behind `app/adapters/base.py` (`ProviderAdapter`).
- Use `MockProviderAdapter` (`provider_key="mock"`, `provider_mode="simulated"`) to mimic the PayFast Pakistan Raast P2M lifecycle conceptually:
  - Branch sale creation -> unique sale reference + idempotency key -> simulated EMVCo-style Raast QR payload (`BEACON-SIMULATED-RAAST|...`) -> signed server-to-server webhook (`X-Beacon-Mock-Signature`) -> atomic transition -> live cashier update & head-office dashboard.
- **Strict Honesty & Security Guardrails:**
  - `MockProviderAdapter` uses Beacon's explicit simulator headers (`X-Beacon-Mock-*`) and is **never** presented as PayFast's or Safepay's real signature scheme.
  - Every UI screen displays a prominent **`SIMULATED PAYMENTS`** badge while running in simulated mode.
  - Placeholders (`PAYFAST_PK_*` and `SAFEPAY_*`) are kept in `.env.example` and `app/core/config.py`, and `get_provider_adapter("payfast_pk")` fails explicitly with `ProviderNotConfiguredError` until real verified docs and credentials arrive.

---

## 5. Questions & Outreach Drafts for Rohaib to Send Today

### Draft 1 — PayFast Pakistan (`gopayfast.com` / `+92 (21) 37132793`)
> **Subject:** Sandbox Access & Raast P2M Dynamic QR / Webhook Docs — Multi-Branch Payment Confirmation Prototype  
>  
> Hi PayFast Integrations Team,  
>  
> I am building **Beacon**, a branch-level Raast QR payment confirmation dashboard for multi-branch retail merchants in Pakistan (helping cashiers see instant confirmed payments per counter without accessing the company bank portal, while head office tracks branch-wise totals).  
>  
> Could you please share sandbox/UAT credentials and integration documentation covering:  
> 1. **Dynamic Raast P2M QR generation API** (endpoint, authentication/token step, request/response fields, expiry options).  
> 2. **Server-to-server webhook / callback format** for incoming Raast QR payments and the **signature verification scheme**.  
> 3. **Payment status inquiry / reconciliation API** for polling missed callbacks.  
> 4. **Multi-branch tagging:** Can multiple branches/cashiers operate under one PayFast merchant account using unique `BASKET_ID` / reference or metadata fields?  
> 5. **Partner / pilot path:** What onboarding path applies for a software layer integrating on behalf of PayFast merchants without holding funds?  
>  
> Best regards,  
> Rohaib

### Draft 2 — Safepay (`getsafepay.com` / `sandbox.api.getsafepay.com` Fallback)
> **Subject:** Raast Dynamic QR Sandbox Enablement for Multi-Branch Confirmation Prototype  
>  
> Hi Safepay Team,  
>  
> I have signed up on `sandbox.api.getsafepay.com` and am evaluating Safepay as the payment confirmation rail for **Beacon**, a branch-level Raast QR confirmation layer for multi-branch Pakistani merchants.  
>  
> Could you confirm:  
> 1. Can **Raast Dynamic QR** (or **Raastwire sandbox**) be enabled on our sandbox account for testing without moving funds?  
> 2. How can a simulated Raast QR payment be triggered in sandbox to fire signed webhooks?  
> 3. What is the recommended way to tag branch and cashier references under one merchant account (e.g., `order_id` or merchant metadata), and what is the status lookup endpoint if a webhook is delayed?  
>  
> Best regards,  
> Rohaib


---

## 6. Day 3 Integration Status (Open Sandbox Milestone)

- **Real Sandbox Status:** **PayFast Pakistan** (`PAYFAST_PK_*`) and **Safepay** (`SAFEPAY_*`) sandbox credentials and official PayFast Pakistan Raast P2M endpoint/webhook documentation remain **pending**. Real sandbox integration is therefore retained explicitly as an open milestone.
- **Completed in Day 3 (Option A — PayFast-Flow Simulator & Reconciliation):**
  - Added durable simulated provider ledger (`mock_provider_transactions` via migration `0002_mock_provider_ledger`) mimicking PayFast Pakistan's 2-step session-token (`SIMTOK-*`) + dynamic QR flow.
  - Implemented authoritative `MockProviderAdapter.get_payment_status`, dropped-webhook simulation (`paid_silent` in `/simulator`), automatic payment recovery (`reconcile_sale_with_provider`), and a 6-field Beacon-vs-Provider comparison view (`POST /cashier/sales/{id}/reconcile` and `POST /api/sales/{id}/reconcile`).
  - Added plug-and-play `PayFastPakistanAdapter` skeleton (`app/adapters/payfast_pk/adapter.py`) with zero fabricated wire formats and an explicit guardrail blocking PayFast South Africa (`payfast.co.za`) URLs.
- **Pitch / Video Disclosure:** All demonstrations created prior to receiving and verifying real sandbox credentials must continue displaying the **`SIMULATED PAYMENTS`** badge.
