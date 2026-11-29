(function () {
  const root = document.getElementById("sale-live-root");
  if (!root) return;

  const saleId = root.dataset.saleId;
  let currentStatus = root.dataset.status || "pending";
  let isTerminal = root.dataset.isTerminal === "true";
  const expiresIso = root.dataset.expiresAtIso || "";

  const card = document.getElementById("sale-card");
  const statusBadge = document.getElementById("sale-status-badge");
  const connBadge = document.getElementById("sse-conn-badge");
  const banner = document.getElementById("sale-banner");
  const qrPanel = document.getElementById("qr-panel");
  const paymentIdEl = document.getElementById("sale-provider-payment-id");
  const paidAtEl = document.getElementById("sale-paid-at-pkt");
  const countdownEl = document.getElementById("sale-countdown");

  function setConnBadge(text, cls) {
    if (!connBadge) return;
    connBadge.textContent = text;
    connBadge.className = "conn-pill " + cls;
  }

  function applySaleState(state) {
    if (!state || !state.status) return;
    currentStatus = state.status;
    isTerminal = Boolean(state.is_terminal);

    if (card) {
      card.className = "card sale-status-card sale-card-" + state.status;
    }
    if (statusBadge) {
      statusBadge.className = "status-pill status-" + state.status;
      statusBadge.textContent = state.status_label || state.status.toUpperCase();
    }
    if (paymentIdEl) {
      paymentIdEl.textContent = state.provider_payment_id || "Awaiting confirmation";
    }
    if (paidAtEl) {
      paidAtEl.textContent = state.paid_at_pkt || "—";
    }
    if (qrPanel) {
      qrPanel.hidden = state.status !== "pending";
    }
    if (banner) {
      banner.className = "sale-banner sale-banner-" + state.status;
      let titleText = "Awaiting Customer Scan & Confirmation";
      let detailText =
        "This screen updates automatically as soon as Beacon receives a verified payment webhook.";
      if (state.status === "paid") {
        titleText = "Payment Confirmed — " + state.amount_formatted + " Paid";
        detailText =
          "Provider Ref: " +
          (state.provider_payment_id || "—") +
          " • Paid at " +
          (state.paid_at_pkt || "—");
      } else if (state.status === "expired") {
        titleText = "QR Code Expired";
        detailText =
          "This QR expired at " +
          (state.expires_at_pkt || "—") +
          ". Start a fresh sale if the customer still wants to pay.";
      } else if (state.status === "review_required") {
        titleText = "Needs Review";
        detailText =
          state.review_reason ||
          "Confirmation flagged for head-office reconciliation review.";
      } else if (state.status === "creation_failed") {
        titleText = "QR Creation Failed";
        detailText =
          state.failure_reason ||
          "Could not generate a QR code from the payment provider.";
      }
      banner.innerHTML = "";
      const titleDiv = document.createElement("div");
      titleDiv.className = "banner-title";
      titleDiv.textContent = titleText;
      const detailDiv = document.createElement("div");
      detailDiv.className = "banner-detail";
      detailDiv.textContent = detailText;
      banner.appendChild(titleDiv);
      banner.appendChild(detailDiv);
    }

    if (isTerminal) {
      setConnBadge("Confirmed Final", "conn-final");
      if (countdownEl) countdownEl.textContent = "—";
    }
  }

  function updateCountdown() {
    if (!countdownEl) return;
    if (currentStatus !== "pending" || !expiresIso) {
      countdownEl.textContent = "—";
      return;
    }
    const diffMs = new Date(expiresIso).getTime() - Date.now();
    if (diffMs <= 0) {
      countdownEl.textContent = "00:00 (Expired)";
      return;
    }
    const totalSec = Math.floor(diffMs / 1000);
    const mins = String(Math.floor(totalSec / 60)).padStart(2, "0");
    const secs = String(totalSec % 60).padStart(2, "0");
    countdownEl.textContent = mins + ":" + secs;
  }

  updateCountdown();
  const countdownTimer = setInterval(updateCountdown, 1000);

  if (isTerminal) {
    setConnBadge("Confirmed Final", "conn-final");
    clearInterval(countdownTimer);
    return;
  }

  if (typeof EventSource !== "undefined" && saleId) {
    const source = new EventSource("/cashier/sales/" + saleId + "/stream");
    source.addEventListener("open", () => {
      if (!isTerminal) setConnBadge("Live Connected", "conn-live");
    });
    source.addEventListener("status", (event) => {
      try {
        const data = JSON.parse(event.data);
        applySaleState(data);
        if (data.is_terminal) {
          source.close();
          clearInterval(countdownTimer);
        }
      } catch (err) {
        console.error("Failed to parse SSE payload", err);
      }
    });
    source.addEventListener("error", () => {
      if (isTerminal) {
        source.close();
      } else {
        setConnBadge("Reconnecting…", "conn-reconnecting");
      }
    });
  }
})();
