(function () {
  function restoreButtons() {
    document.querySelectorAll("[data-loading-text]").forEach((btn) => {
      if (btn.dataset.originalText) {
        btn.textContent = btn.dataset.originalText;
      }
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
    });
  }

  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;

    const candidate =
      event.submitter instanceof HTMLElement
        ? event.submitter
        : form.querySelector('button[type="submit"][data-loading-text]');
    if (!candidate || !candidate.dataset || !candidate.dataset.loadingText) {
      return;
    }
    if (candidate.hasAttribute("name")) {
      return;
    }

    if (!candidate.dataset.originalText) {
      candidate.dataset.originalText = candidate.textContent || "";
    }
    candidate.textContent = candidate.dataset.loadingText;
    candidate.disabled = true;
    candidate.setAttribute("aria-busy", "true");
  });

  window.addEventListener("pageshow", restoreButtons);
})();
