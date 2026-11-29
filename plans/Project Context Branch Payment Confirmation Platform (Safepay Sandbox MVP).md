# Project Context: Branch Payment Confirmation Platform (Safepay Sandbox MVP)

**Owner:** Rohaib (full stack software engineer, business automation) **Date written:** November 10, 2026 **Purpose of this document:** Give a developer AI full context on the idea, the market, the technical approach, and the current objective, so it can help build the MVP without re-asking the basics.

---

## 1. The Problem

In Pakistan, more customers pay by phone (Raast QR, bank apps, wallets) instead of cash or cards. Many shops, pharmacies, clinics, bakeries and sweet shops do not have card machines, so they hand out a QR code that points to a **single company bank account**.

The pain point is **payment confirmation at the counter**:

- The cashier cannot see the company bank account. Only upper management or the account holder can.
- The customer scans, pays (e.g. PKR 2,500 at a clinic, PKR 2,000 at Al Khan Bakery) and then waits while the cashier phones someone to verify the money arrived.
- This is a nuisance for customers and a cost for brands that care about service quality.
- Managers must keep a phone in hand all day and manually tick off payments. We want to **eliminate this manual step**.
- Multi-branch businesses (for example 10 branches sharing one QR and one account) have it worse: no branch-level visibility into who paid what and when.

There is also a fraud angle: fake payment screenshots and spoofed SMS messages. The only trustworthy confirmation is one that comes from the payment network or provider itself.

## 2. The Core Idea

Build a **branch-aware payment confirmation layer**:

1. Each sale at a branch gets a **dynamic QR code** with a known amount and a unique reference (branch, cashier, sale ID).
2. The customer pays through any Raast-enabled bank app or wallet.
3. The payment provider sends our server a **signed webhook** when the payment succeeds.
4. Our app instantly shows the cashier a **green "Paid" screen** for that exact sale.
5. A **centralized dashboard** shows who paid what, when, at which branch, with reconciliation against settlement.

No manager holding a phone. No cashier calling anyone. No banking app access given to anyone.

## 3. Key Principles and Constraints

- **We never touch the money.** Funds go from the customer's bank straight to the merchant's account. Our system only receives confirmations.
- **We never read bank apps, SMS or notifications.** SMS or notification scraping is fragile, a security and policy risk, and spoofable. Not the approach.
- **No vendor will give banking app access**, and we should not ask for it.
- **Provider-sourced confirmation only:** trust the signed webhook (and optionally a status API check), never a client-side success page or a screenshot.
- **Adapter layer:** build one connector per provider (Safepay first, others later) behind a common internal interface, so the branch dashboard works across banks and aggregators.
- **Unique reference per payment** is mandatory for reliable reconciliation.

## 4. Market Research Summary

### Pakistan

- **Raast P2M** (State Bank of Pakistan) is the instant person-to-merchant rail. Raast QR follows the EMVCo merchant-presented standard.
- Providers offering Raast QR to merchants include JazzCash Business, Bank Alfalah (Alfa app, Raast P2M and Request to Pay), AssanPay, Safepay, PayFast (including Rah-e-Raast for delivery payments), Rapid Gateway and others.
- **1LINK 1GO (Raast P2M)** is the national-switch product for merchants and merchant aggregators. It uses ISO 20022 APIs and supports QR, Raast alias, IBAN and Request to Pay. It has a sandbox developer portal. Aggregators such as Foreepay and Finnect have been onboarded.
- Most existing offerings confirm payment to the **account holder** or show it in a merchant portal. We found no clear product focused on **branch-level, cashier-facing, automatic confirmation across many branches on one account** in Pakistan.
- Not every bank exposes a developer API or webhooks for incoming Raast credits. Some only provide QR generation and statement downloads. Confirming webhook availability is the key technical gate.

### Global

- India's **UPI soundbox** model (Paytm, PhonePe speakers, plus phone apps like Sitebot Soundbox) announces each payment aloud and offers dashboards and team or multi-counter modes. NPCI is planning a universal soundbox. This validates the concept; our differentiator is a Pakistan-specific, branch-aware confirmation and reporting layer.

## 5. What Is an Aggregator (Plain Explanation)

Raast is a national highway that only banks and licensed entities can drive on. A **merchant aggregator** is a licensed company with a direct connection to that highway. It onboards many small merchants under its umbrella, issues QR codes, receives the official payment confirmations from the network, and forwards them to merchants (for example via webhooks). The aggregator receives confirmations and settles funds to merchants through a settlement bank.

### Path A: Become an aggregator (not for MVP)

- Registered company, **SBP licence as a Payment Service Provider (PSP)**, reported minimum capital around **PKR 200 million**.
- AML/CFT controls, audited IT security, local staffed presence, settlement bank partner, and technical certification with 1LINK or Raast.
- Slow, regulated, capital heavy.

### Path B: Partner with an existing provider or bank (chosen direction)

- The provider already holds licences, merchant relationships and the live payment events.
- We build the branch-aware software; the provider handles regulation, KYC and settlement.
- Possible commercial models: sell the product to the provider, build it as a contractor, or run a pilot partnership where the provider owns the integration and we own the software.

## 6. Chosen Strategy

1. **Do not ask anyone for access to private data.** Prototype against a public **sandbox** to prove the concept.
2. Build a working demo dedicated to **Safepay** (Raast on Safepay offers dynamic QR, static QR, Request to Pay Later, webhooks and reconciliation, with public API docs).
3. Use the demo as a pitch asset for Safepay, SadaPay, Meezan or similar platforms: a working branch dashboard speaks louder than a slide deck.
4. Later, generalize through the adapter layer to other providers (1LINK 1GO sandbox is a second candidate).

**Open question to verify early:** whether Safepay (or any partner) supports many branches or cashiers under one merchant account, and how metadata or reference fields can carry branch and cashier IDs.

## 7. Current Objective (MVP)

Build a FastAPI application, tested against the **Safepay sandbox**, that proves this flow end to end:

1. Create a sale at a branch (branch ID, cashier ID, amount).
2. Generate a **dynamic Raast QR** via the Safepay sandbox API with a unique reference.
3. Simulate payments in the sandbox (run multiple test transactions with different amounts and branches).
4. Receive and **verify the signed webhook**, then mark the sale as paid.
5. Show the cashier a live **Paid / Pending / Expired** status.
6. Show a central dashboard: transactions by branch, cashier, time, status, with totals.
7. Verify correctness by comparing our records against what the sandbox reports.

**Success criteria:** every sandbox payment appears in our system with the right branch, amount and timestamp, with no manual entry, no duplicates, and no missed events.

## 8. Proposed Technical Design

**Stack:** Python, **FastAPI**, PostgreSQL (SQLite acceptable for first prototype), SQLAlchemy, Pydantic, background tasks for retries, WebSocket or Server-Sent Events for live cashier updates, simple web frontend (React or plain HTML) for cashier and dashboard views.

**Suggested data model:**

- `merchants` (id, name, provider, provider credentials reference)
- `branches` (id, merchant\_id, name, city)
- `cashiers` (id, branch\_id, name, pin or login)
- `sales` (id, branch\_id, cashier\_id, amount, currency PKR, reference, status, qr\_payload, created\_at, paid\_at, expires\_at)
- `payment_events` (id, sale\_id, provider, provider\_txn\_id, raw\_payload, signature\_valid, received\_at)

**Core endpoints (suggested):**

- `POST /sales` creates a sale and requests a dynamic QR from the provider.
- `GET /sales/{id}` returns status for the cashier screen.
- `POST /webhooks/safepay` receives provider events; must verify the signature, be idempotent, and return quickly.
- `GET /dashboard/summary` and `GET /dashboard/transactions` with filters for branch, cashier and date.
- `GET /stream/sales/{id}` (SSE or WebSocket) pushes live status.

**Provider adapter interface (internal):**

- `create_dynamic_qr(amount, reference, metadata)`
- `verify_webhook(headers, body)`
- `get_payment_status(reference)` as a fallback check
- `normalize_event(payload)` into our internal event shape

**Reliability rules:**

- Idempotent webhook handling (dedupe on provider transaction ID).
- Always confirm via signature; optionally re-check status via API before marking paid.
- Polling fallback if a webhook is delayed.
- Expire unpaid sales after a set time.
- Log raw payloads for audit and debugging.
- Store secrets in environment variables, never in code.

## 9. Task List

1. Read the Safepay Raast docs (Raastwire overview and API reference) and confirm: sandbox access, dynamic QR creation, metadata or reference fields, webhook events, signature verification method, and any multi-branch support.
2. Create a Safepay sandbox account and obtain test keys.
3. Scaffold the FastAPI project with config, database and migrations.
4. Implement the data models above.
5. Build the Safepay adapter: create dynamic QR, verify webhook, fetch status.
6. Implement the sale creation flow and QR display.
7. Implement the webhook receiver with signature check and idempotency.
8. Expose a tunnel (for example ngrok) so the sandbox can reach the local webhook.
9. Build the live cashier status view.
10. Build the central dashboard with branch and cashier filters.
11. Run a test matrix: many payments, multiple branches, duplicate webhooks, delayed webhooks, expired QR, failed payments, wrong amounts.
12. Write a short results report comparing our records against sandbox data.
13. Prepare a demo and a pitch outline for Safepay, SadaPay, Meezan or similar.
14. Later: add a second adapter (1LINK 1GO sandbox) to prove the multi-provider design.

## 10. Risks and Open Questions

- Does Safepay support per-branch or per-cashier tagging under one merchant account?
- Can a software company access sandbox and later production without becoming a licensed entity?
- Do banks and providers expose reliable webhooks for incoming Raast credits? (Some do not.)
- Will providers prefer to build this feature themselves?
- Fraud: ensure confirmation never relies on customer-supplied screenshots.
- Data protection: keep stored customer data minimal (amount, reference, time; avoid personal data unless needed).
- Legal and regulatory advice should come from a qualified professional before any production launch.

## 11. Notes for the Developer AI

- Do not invent API fields, routes or signature schemes. If documentation is missing, state clearly what is unverified and ask Rohaib.
- Prefer simple, testable code. Rohaib is an experienced full stack engineer, so skip basics and focus on design decisions and edge cases.
- Never design anything that reads bank apps, SMS or notifications, or that holds customer funds.
- Keep provider logic isolated behind the adapter interface.

---

## 12. Update: Provider Choice (PayFast Pakistan vs Safepay)

**Date of update:** November 10, 2026

Rohaib prefers to build the demo against **PayFast Pakistan** (gopayfast.com), a startup-focused gateway he already knows. **Safepay** remains the documented fallback. The sections above that say "Safepay sandbox" should be read as "the chosen provider's sandbox", which is currently PayFast Pakistan if access is granted, otherwise Safepay.

### What was verified about PayFast Pakistan

- PayFast Pakistan (gopayfast.com) was reported as the first payment gateway to enable **Raast P2M** in Pakistan.
- It states that **dynamic and static QR codes** can be generated through its portal, business app, or **APIs**, for in-store payments.
- It supports **Request to Pay (RTP Now and RTP Later)**.
- It also offers other channels (cards, wallets, bank transfers, billing, payment links, point of sale).

### What is NOT yet confirmed (verify first)

- Whether PayFast Pakistan offers a **public sandbox** and how to get credentials.
- Whether it sends **webhooks or callbacks** for Raast QR payments, the event payload format, and the **signature verification method**.
- Whether a **reference or metadata field** can carry branch and cashier IDs on a dynamic QR.
- Whether many branches or cashiers can sit under **one merchant account**.
- Whether a software company that is not a licensed PSP can get sandbox and later production access.

**Where to look:** gopayfast.com/docs, or email PayFast support asking for sandbox credentials and Raast QR webhook documentation.

### Critical warning: two different companies named PayFast

There is a **South African company called Payfast** (developers.payfast.co.za, payfast.io) that is **unrelated** to PayFast Pakistan. Its documentation uses ZAR, a different API, and different webhook formats. **Do not use the South African docs or code samples** for this project. If a search result or doc page mentions ZAR, cents, or payfast.co.za, it is the wrong company.

### Fallback plan

If PayFast Pakistan does not provide sandbox access or webhook docs quickly, switch the adapter to **Safepay**, which publishes its Raast documentation openly (dynamic QR, static QR, RTP Later, webhooks, reconciliation). The provider adapter interface in Section 8 exists precisely so the provider can be swapped without changing the branch dashboard.

### Instruction for the developer AI

Until PayFast Pakistan's docs are in hand, build against the **adapter interface** with a mock provider that simulates dynamic QR creation and signed webhooks. Then plug in the real provider once credentials and docs are confirmed. Do not guess PayFast field names, routes or signature schemes.
