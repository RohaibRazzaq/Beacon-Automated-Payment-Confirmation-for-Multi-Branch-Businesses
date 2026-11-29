# Beacon implementation plan

Beacon: Automated Payment Confirmation for Multi-Branch Businesses

Prepared November 21, 2026. Proposed build week November 23–29, 2026, Asia/Karachi. These dates assume “next week” means the coming Monday through Sunday. Day numbers can shift together if we start earlier.

## Target outcome

Deliver a runnable MVP and a 45–60 second pitch video showing a sale created at one branch, a dynamic QR, an authenticated payment confirmation appearing at the correct cashier, and the transaction appearing in the head-office dashboard. Demonstrate two branches operating under one demo merchant account.

The preferred evidence is an end-to-end transaction in the chosen provider’s Raast sandbox. A working simulator provides an independent deliverable if provider access takes longer. Any simulator footage must visibly identify simulated payments, and the delivery report must state which integration remains pending. Sandbox and simulated demonstrations are distinct completion milestones.

## Current starting point

The project folder contains the project context, pitch playbook, and README. Application implementation has yet to begin. The playbook’s “working prototype” wording is a future pitch template and must be updated to the actual verified status before sharing.

The November 10 provider update takes precedence over earlier Safepay-specific sections. PayFast Pakistan is preferred, with Safepay as fallback. All technical details must come from the selected product’s current documentation. Safepay merchant checkout and aggregator APIs require separate verification because credentials and webhook contracts may differ.

## MVP scope

- One demo business, two branches, at least two cashier identities, and one administrator.
- Cashier login bound to a branch. Cashier creates a PKR sale, receives its QR, sees amount, reference, expiry, connection state, and current payment status, then starts the next sale.
- Unique sale reference and stored provider payment identifier for reliable matching. Branch and cashier mapping can remain in Beacon when the provider returns a stable identifier. Embedded branch metadata is optional if this mapping is reliable.
- Authenticated provider events, durable event storage, idempotent processing, and live cashier updates.
- Head-office dashboard with transaction list, paid total, pending and expired counts, and filters for branch, cashier, date, and status. Totals always reflect the active filters.
- Reconciliation against the provider’s payment-status API or available sandbox export. Report settlement reconciliation separately if the sandbox supplies settlement records.
- Repeatable demo fixtures and reset command, setup instructions, focused verification results, and pitch video files.

Later work includes additional real provider adapters, self-service merchant onboarding, subscriptions, refunds, native mobile apps, soundbox hardware, advanced analytics, and production rollout. Beacon receives confirmation data while the provider handles payment processing and settlement. The exact settlement destination and schedule remain provider-dependent and must be confirmed before making pitch claims.

## Implementation choices

Use FastAPI, SQLAlchemy, Alembic, and PostgreSQL. Use server-rendered HTML with a small amount of JavaScript for the cashier and dashboard to keep the first release focused. Use Server-Sent Events for live status and reconnect with a fresh status read. Use integer minor units for money, explicit PKR currency, UTC storage, and Asia/Karachi display and date-filter boundaries.

Keep provider logic behind an adapter for QR creation, event authentication and normalization, and status lookup. Implement a mock provider first, followed by one verified sandbox adapter. Mock signatures belong to the simulator contract and must never be presented as a provider’s signature scheme.

Store merchants, branches, cashiers/users, sales, and payment events. Add a durable database-backed processing and reconciliation worker with bounded retries. Store external identifiers under provider and merchant scope. Scope event deduplication to the documented event identifier, and enforce payment application idempotency separately so multiple legitimate events for one payment can be retained.

Initial internal routes include sale creation and lookup, a sale status stream, provider-specific webhook reception, dashboard queries, and simulator controls. Final provider endpoints and payloads depend on verified documentation.

## Day 1 — Provider feasibility and foundation

- Verify PayFast Pakistan’s sandbox access, dynamic Raast QR API, payment simulation method, authenticated callback contract, stable payment reference, status lookup, and merchant/branch arrangement.
- Check Safepay access in the same period so fallback access can proceed without waiting for PayFast. Verify Raast enablement specifically, beyond general payment gateway credentials.
- Record documentation links, verified facts, missing access, and the selected integration product. Prepare any support questions for Rohaib to send.
- Scaffold the backend, configuration, database migrations, and demo merchant, branches, users, and sessions.
- Define adapter results and sale lifecycle, including payment creation failure, pending, paid, expired, and review-required cases.

Exit evidence: application starts, migrations run, demo users log in, and provider feasibility findings are recorded. If PayFast access or its contract is unavailable by the end of Day 1, prioritize the Safepay feasibility path. Start mock implementation regardless of provider response times.

## Day 2 — Complete the simulated cashier flow

- Create a sale with an idempotency key to prevent accidental duplicate payment requests.
- Generate a simulator QR and display amount, reference, expiry, and pending status.
- Build separate simulator controls that send authenticated test events through the webhook entry point.
- Persist incoming events before acknowledgement and apply sale transitions atomically.
- Stream the resulting status to the correct cashier and restore current state after refresh or reconnect.

Exit evidence: a simulated payment changes the intended sale to Paid, survives an application restart, and leaves another branch’s sale untouched.

## Day 3 — Integrate the selected provider sandbox

- Implement QR creation, authenticated event verification, event normalization, and status lookup from the selected documentation.
- Configure an HTTPS webhook tunnel and sandbox event subscription.
- Execute a payment using the provider’s documented sandbox simulation procedure.
- Record the provider transaction identifier and compare branch, amount, currency, status, and timestamps with Beacon.

Exit evidence: one verified sandbox transaction completes through the normal cashier flow. If access is still pending, continue with the simulator and retain sandbox integration as an open milestone. Record the access dependency and adapt the video script to the verified mode.

## Day 4 — Head-office dashboard and access boundaries

- Build summary totals, transaction history, and branch, cashier, date, and status filters.
- Demonstrate simultaneous sales at both branches, including equal amounts, to prove matching uses identifiers.
- Enforce server-side merchant and branch permissions for sale creation, lookup, status streams, and dashboard queries.
- Make cashier views usable on a phone and tablet, and make statuses readable through text and color.

Exit evidence: the administrator sees both branches and accurate filtered totals, while a cashier accesses only the authorized branch.

## Day 5 — Reliability and reconciliation

- Verify duplicate delivery, concurrent processing, out-of-order events, invalid authentication, unknown references, and amount or currency mismatch.
- Confirm a failed or pending event cannot overwrite Paid, and one provider payment cannot pay multiple sales.
- Distinguish local QR expiry from authoritative provider payment status. Reconcile late confirmations and route ambiguous cases for review.
- Exercise provider timeouts, ambiguous QR creation responses, delayed or missing webhooks, worker restart, and cashier reconnect. Reuse provider idempotency features where documented and reconcile ambiguous creation before retrying.
- Run bounded status checks for outstanding sales and record disagreements against provider records.

Exit evidence: automated checks cover the payment invariants and access boundaries, plus a recorded run of at least 20 transactions across both branches. The report states mode, cases, results, mismatches, and remaining dependencies. Simulated cases supplement whichever cases the sandbox can exercise.

## Day 6 — Demo rehearsal and video preparation

- Polish QR readability, clear error messages, payment status, loading states, and retry guidance.
- Add a repeatable setup and demo reset that cannot target a real provider environment.
- Rehearse the full flow from clean demo data with two cashier sessions and the administrator view.
- Draft the final narration, captions, and a single slide stating the problem and pilot request.
- Prepare a short README runbook and results summary so the demo can be reproduced.

Exit evidence: two consecutive rehearsals complete successfully and every pitch claim matches the tested integration mode.

## Day 7 — Record and deliver

- Capture a 45–60 second MP4 with legible screens and captions. Use English captions and proposed English narration, subject to Rohaib’s preference.
- Allocate about 8 seconds to the counter confirmation problem, 12 seconds to sale and QR creation, 15 seconds to payment confirmation, 15 seconds to branch reporting, and 10 seconds to the pilot request.
- Keep a clear Sandbox or Simulated payments label visible during the payment demonstration. Avoid exposing credentials or real customer information.
- Check video playback, captions, readability, audio if included, and consistency with the actual payment and dashboard sequence.
- Deliver the runnable MVP, setup guide, verification report, recording script, and final video. Prepare sharing copy for Rohaib to review.

Exit evidence: the app runs from documented setup, the core flow is verified in its stated mode, and the final video plays successfully. Actual vendor outreach and public hosting are separate follow-up actions.

## Completion checklist

- [ ] Two branches share one demo merchant/provider account and retain separate cashier visibility.
- [ ] Every sale has an immutable branch, cashier, amount, currency, and unique reference.
- [ ] Sale creation and external payment creation handle retries consistently.
- [ ] Payment confirmation is authenticated and matched to the correct sale.
- [ ] Duplicate, concurrent, and out-of-order events preserve correct balances and status.
- [ ] Cashier updates survive refresh, reconnect, and process restart.
- [ ] Dashboard filters and totals agree with stored verified payments.
- [ ] Reconciliation detects and recovers missing notifications where status access permits.
- [ ] Focused verification results and the 20-transaction demonstration are recorded.
- [ ] Real sandbox integration status and any simulator use are explicit.
- [ ] The final 45–60 second video is playable and ready for Rohaib to share.

## Input needed from Rohaib

Existing provider access, relevant documentation, and any provider contact would determine the fastest sandbox path. Put keys in local environment configuration when implementation begins. The working assumption is that the first pitch targets payment providers and banks, following the playbook. If it instead targets shop owners, the script should emphasize checkout speed and branch visibility. Neither audience choice blocks the core implementation.

## Sources

- Local project context, including the November 10 provider-choice update.
- Local Pitch Playbook, including its proof checklist and demo script.
- Safepay API reference, https://apidocs.getsafepay.com/ — surfaced reference indicates Raast merchant enablement requires contacting Safepay. Exact access and contracts remain a Day 1 verification task.
- Official Safepay Raast SDK, https://github.com/getsafepay/safepay-raast-sdk — confirms an aggregator-specific API surface that must be distinguished from merchant checkout.

The PayFast Pakistan website returned HTTP 403 during planning. Its Raast sandbox and callback capabilities remain unverified.
