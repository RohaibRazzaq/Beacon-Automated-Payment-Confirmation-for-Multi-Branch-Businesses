# Beacon 45–60s Demo Script, Timed Captions & Screen Choreography

**Target Duration:** 58 seconds (within the 45–60 second limit)  
**Target Resolution:** 1920x1080 or 1280x720 MP4, legible font scaling (`110%` browser zoom recommended)  
**Verified Mode:** **Simulated Payments** (`SIMULATED PAYMENTS` badge must remain clearly visible on every screen capture).  
**Safety Check:** Use only demo fixtures (`Al Khan Bakery`, `BR-01`, `BR-02`, `BeaconDemo123!`). Never show real customer names, phone numbers, bank accounts, or real API keys.

---

## 1. Screen Layout Setup Before Pressing Record

Open 3 side-by-side browser windows (plus the closing pitch slide tab ready in the foreground window) after running `.\.venv\Scripts\python.exe scripts\reset_demo.py`:

1. **Window A (Left — Gulberg Counter):** Signed in as `cashier_gulberg` at `http://127.0.0.1:8000/cashier` (`BR-01` Gulberg Branch).
2. **Window B (Middle — DHA Counter):** Signed in as `cashier_dha` (use a Private/Incognito profile so cookies stay separate) at `http://127.0.0.1:8000/cashier` (`BR-02` DHA Branch).
3. **Window C (Right — Head Office + Simulator):** Signed in as `admin` with two tabs:
   - Tab 1: `http://127.0.0.1:8000/admin`
   - Tab 2: `http://127.0.0.1:8000/simulator`
4. **Slide Tab (Ready in Window C or Slide Overlay):** Open `docs/pitch/pilot-one-slide.html` locally in Chrome for the opening/closing cut.

---

## 2. Segment-by-Segment Script & Visual Actions (58s Total)

### Segment 1: The Counter Confirmation Problem (`0:00 – 0:08`, 8s)
- **Visual:** Start on `docs/pitch/pilot-one-slide.html` showing the headline problem, then cut cleanly to the 3 Beacon windows.
- **Narration:**
  > "Across Pakistan, shops with multiple branches share one Raast account. Customers pay by QR, and cashiers call head office just to confirm the money arrived."
- **On-Screen Caption:** `Multi-branch shops share one account—cashiers can't verify Raast QR payments.`

### Segment 2: Dynamic Branch Sale & QR Creation (`0:08 – 0:20`, 12s)
- **Visual:**
  - `0:08`: In Window A (Gulberg), click **PKR 2,000** preset -> **Generate QR & Wait for Payment**. High-contrast QR + `SIMULATED PAYMENTS` badge appear.
  - `0:14`: In Window B (DHA), click **PKR 2,000** preset -> **Generate QR & Wait for Payment**. Notice both counters hold equal `PKR 2,000.00` sales with distinct `BCN-BR-01-...` and `BCN-BR-02-...` references.
- **Narration:**
  > "With Beacon, each counter creates a PKR sale tied strictly to its branch and reference—even when Gulberg and DHA ring up identical two-thousand-rupee bills at the same time."
- **On-Screen Caption:** `Each counter gets a unique reference & QR—matching never guesses by amount.`

### Segment 3: Payment Confirmation & Instant Green Screen (`0:20 – 0:35`, 15s)
- **Visual:**
  - `0:20`: Switch Window C to `/simulator` tab, verify the `SIMULATED PAYMENTS` badge, and click **Simulate Paid** for `BR-01` (Gulberg).
  - `0:23`: Watch Window A turn emerald green automatically (**✓ Paid — Payment Confirmed**) via live Server-Sent Events without refreshing, while Window B (DHA) stays **◷ Waiting for Payment**.
  - `0:29`: Click **Paid (Drop Webhook)** for `BR-02` (DHA) to demonstrate resilient recovery next.
- **Narration:**
  > "In this simulated provider demo, a signed webhook immediately turns Gulberg's counter screen green in real time—without exposing bank apps, holding funds, or leaking across branches."
- **On-Screen Caption:** `Signed webhook turns Gulberg green instantly (Simulated mode); DHA stays isolated.`

### Segment 4: Head-Office Dashboard & Dropped-Webhook Recovery (`0:35 – 0:50`, 15s)
- **Visual:**
  - `0:35`: Switch Window C to `/admin`, click **Run Reconciliation Sweep** -> banner shows `Recovered paid: 1` and DHA flips to **✓ Paid**.
  - `0:42`: Show **Paid Total (Filtered): PKR 4,000.00** (`BR-01: PKR 2,000.00`, `BR-02: PKR 2,000.00`), then click **Apply Filters** for `BR-01` to show `PKR 2,000.00`.
- **Narration:**
  > "Even when a notification is dropped, Beacon's reconciliation sweep recovers it from provider status lookup—giving head office exact branch totals filtered by branch, cashier, and Pakistan time."
- **On-Screen Caption:** `Reconciliation sweep recovers missed events; Head Office tracks exact branch totals.`

### Segment 5: Zero-Custody Architecture & Pilot Request (`0:50 – 0:58`, 8s)
- **Visual:** Cut cleanly to `docs/pitch/pilot-one-slide.html` focusing on the bottom cards (Pluggable Adapter + 15-Minute Pilot Request).
- **Narration:**
  > "We never touch money or read SMS. All backend logic sits behind a provider adapter ready to plug into your Raast P2M sandbox. Can we take fifteen minutes to wire a pilot with one merchant?"
- **On-Screen Caption:** `Zero custody. Adapter ready for your Raast sandbox. Let's run a 1-merchant pilot.`

---

## 3. Ready-to-Use Timed SRT Captions

```srt
1
00:00:00,000 --> 00:00:08,000
Multi-branch businesses share one account—cashiers must phone head office to confirm QR payments.

2
00:00:08,000 --> 00:00:14,000
Beacon creates a branch-locked dynamic QR with a unique reference for each counter sale.

3
00:00:14,000 --> 00:00:20,000
Even identical PKR 2,000 sales at Gulberg and DHA stay cleanly isolated by reference.

4
00:00:20,000 --> 00:00:29,000
In simulated provider mode, a verified webhook turns Gulberg's counter screen green in real time.

5
00:00:29,000 --> 00:00:35,000
Zero banking credentials shared, zero SMS scraping, and zero cross-branch mix-ups.

6
00:00:35,000 --> 00:00:43,000
If a webhook is dropped, Beacon's bounded reconciliation sweep recovers the confirmation safely.

7
00:00:43,000 --> 00:00:50,000
Head Office sees verified totals in PKR split by branch, cashier, status, and PKT date.

8
00:00:50,000 --> 00:00:58,000
Built behind a provider adapter for Raast P2M. Let's run a 15-minute pilot walkthrough.
```

---

## 4. Claim-to-Evidence Honesty Audit

| Pitch Claim in Video / Slide | Verified Fact & Source | Compliance Status |
| :--- | :--- | :--- |
| "Simulated provider demo" / badge always visible | App displays `SIMULATED PAYMENTS` badge in `base.html` and `SIMULATED QR` on `sale_detail.html` | **Verified** |
| Branch isolation even for simultaneous equal amounts (`PKR 2,000.00`) | Proven in Day 2, Day 4, Day 5 (24-tx run), and Day 6 (2 consecutive rehearsals) | **Verified** |
| Instant green Paid update without page reload | Verified over real ephemeral HTTP/SSE (`sale_status_stream` + `cashier_sale.js`) | **Verified** |
| Recover missed/dropped webhooks with bounded retries | Verified by `reconciliation_worker.py` (`max_attempts` + exponential backoff + `exhausted`) and 47/47 pytest suite | **Verified** |
| "Ready to plug into your Raast P2M sandbox once docs/keys are available" | Adapter boundary (`ProviderAdapter`) + `PayFastPakistanAdapter` placeholder exist; does NOT claim live PayFast/Safepay certification yet | **Honest** |

---

## 5. Short Outreach Templates (Aligned with Simulated MVP)

### LinkedIn Note
> Thanks for connecting, [Name]. Multi-branch shops in Pakistan sharing one bank account still phone head office to confirm Raast QR payments at the counter. I built a FastAPI MVP (currently running in local simulated-provider mode behind a pluggable Raast P2M adapter) that turns verified webhooks into an instant green screen per counter plus branch-wise reconciliation. Here is a 58-second demo: [link]. Would you be open to a 15-minute walkthrough to explore wiring your sandbox for a merchant pilot?

### Cold Email
> **Subject:** Branch-level QR confirmation & reconciliation — 58s demo (pilot ready for sandbox)
>
> Hi [Name],
>
> I'm Rohaib, a full-stack engineer building payment workflow tooling in Pakistan.
>
> Chains, bakeries, clinics, and pharmacies sharing one company account hit a daily bottleneck: customers pay by Raast QR, and cashiers still have to call head office because they can't see the bank account—nor can head office easily see totals split cleanly by counter.
>
> I built **Beacon**, a branch-aware confirmation and reconciliation layer (never touching funds or reading SMS/bank apps). The working MVP is verified across multi-branch concurrency, duplicate/out-of-order callbacks, and dropped-webhook recovery in local **simulated-provider mode**, isolated behind a provider adapter ready for your official Raast P2M API & webhook specs.
>
> Watch the 58-second demo here: [link]
>
> Could we schedule 15 minutes this week to walk through it and explore sandbox access for a small 1–2 merchant pilot?
>
> Best regards,  
> Rohaib  
> [Phone] | [LinkedIn]
