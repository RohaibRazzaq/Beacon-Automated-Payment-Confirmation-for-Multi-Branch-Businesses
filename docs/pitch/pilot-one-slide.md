# Beacon — One-Slide Pilot Summary (Text Reference)

*(HTML visual slide ready to open in any browser for screen capture or PDF export: [pilot-one-slide.html](file:///E:/Beacon%20Automated%20Payment%20Confirmation%20for%20Multi-Branch%20Businesses/docs/pitch/pilot-one-slide.html).)*

---

## 01. The Counter Bottleneck
- Multi-branch businesses in Pakistan (bakeries, pharmacies, clinics, chains) frequently route Raast QR payments into a single company bank or aggregator account.
- Cashiers cannot safely view company bank logins, forcing manual phone calls to head office while customers wait at the counter—and static screenshots or SMS alerts remain spoofable.
- Head office struggles to attribute equal-amount transfers by branch, cashier, and shift.

## 02. How Beacon Solves It (Zero Custody)
- Every counter sale receives an immutable branch, cashier, PKR amount, and unique reference (`BCN-<branch>-<date>-<token>`).
- Dynamic QR creation, signed webhook verification, and status reconciliation sit cleanly behind a single provider adapter interface (`ProviderAdapter`).
- Confirmed webhooks push an instant green **✓ Paid** banner directly to the originating counter via Server-Sent Events (`SSE`) and aggregate totals on the Head Office dashboard.
- **No custody of funds, no banking app access, and no SMS scraping.**

## 03. Verified MVP Status (Simulated Payments Mode)
- **Current Integration Mode:** Verified end-to-end in clearly badged **`SIMULATED PAYMENTS`** mode (`MockProviderAdapter`), mimicking PayFast Pakistan's 2-step Raast P2M flow locally without fabricating vendor endpoints or signatures.
- **Verified Evidence (Automated against PostgreSQL):**
  - Idempotent sale creation & ambiguous timeout creation recovery (`reconcile_creation`).
  - Multi-threaded concurrent webhook serialization (`SELECT ... FOR UPDATE`), duplicate event/payment blocking, and amount/currency mismatch isolation.
  - Bounded DB-backed reconciliation worker with exponential backoff, crash recovery, and silent-pay webhook recovery.

## 04. The Pilot Request
- **Ask:** 15 minutes to demo the working prototype and explore a scoped sandbox pilot for 1–2 multi-branch merchants.
- **What is needed to switch from Simulated to Sandbox:** Official Raast P2M dynamic QR creation API specification, webhook payload & signature verification documentation, and sandbox credentials (PayFast Pakistan `gopayfast.com` or Safepay `getsafepay.com`).
