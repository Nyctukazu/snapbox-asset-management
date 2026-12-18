(function () {
  "use strict";

  function syncExportHref() {
    const exportBtn = document.getElementById("sysact-export-btn");
    const container = document.getElementById("sysact-content-inner");
    if (!exportBtn || !container) return;

    const base = exportBtn.dataset.exportBase || window.location.pathname;
    const url = new URL(base, window.location.origin);
    const { selectedDate, tab, anomalyStatus, userFilter, actionFilter, query } = container.dataset;

    if (selectedDate) url.searchParams.set("date", selectedDate);
    if (tab && tab !== "all") url.searchParams.set("tab", tab);
    if (anomalyStatus) url.searchParams.set("anomaly_status", anomalyStatus);
    if (userFilter) url.searchParams.set("user", userFilter);
    if (actionFilter) url.searchParams.set("action", actionFilter);
    if (query) url.searchParams.set("q", query);
    url.searchParams.set("export", "csv");

    exportBtn.setAttribute("href", url.pathname + url.search);
  }

  function bindCalendarControls() {
    const btn = document.getElementById("sysact-calendar-btn");
    const input = document.getElementById("sysact-calendar-input");
    const container = document.getElementById("sysact-content-inner");
    if (!btn || !input) return;

    btn.onclick = function () {
      if (typeof input.showPicker === "function") {
        try {
          input.showPicker();
          return;
        } catch (_) {
          // Fallback to focus/click below
        }
      }
      input.focus();
      input.click();
    };

    input.onchange = function () {
      if (!input.value) return;
      const base = (container && container.dataset.baseUrl) || window.location.pathname;
      const url = new URL(base, window.location.origin);
      url.searchParams.set("date", input.value);

      if (container) {
        const { tab, anomalyStatus, userFilter, actionFilter, query } = container.dataset;
        if (tab && tab !== "all") url.searchParams.set("tab", tab);
        if (anomalyStatus) url.searchParams.set("anomaly_status", anomalyStatus);
        if (userFilter) url.searchParams.set("user", userFilter);
        if (actionFilter) url.searchParams.set("action", actionFilter);
        if (query) url.searchParams.set("q", query);
      }

      const nextUrl = url.pathname + url.search;
      if (window.htmx && document.getElementById("sysact-content")) {
        window.history.pushState({}, "", nextUrl);
        window.htmx.ajax("GET", nextUrl, {
          target: "#sysact-content",
          swap: "innerHTML",
        });
      } else {
        window.location.href = nextUrl;
      }
    };
  }

  function bindReviewNoteForm() {
    const noteEl = document.getElementById("anomaly-review-note");
    const submitEl = document.getElementById("anomaly-review-submit");
    if (!noteEl || !submitEl) return;

    function updateSubmitState() {
      const hasNote = noteEl.value.trim().length > 0;
      submitEl.disabled = !hasNote;
      submitEl.classList.toggle("is-ready", hasNote);
    }

    noteEl.addEventListener("input", updateSubmitState);
    updateSubmitState();
  }

  document.body.addEventListener("htmx:afterSwap", function (e) {
    if (e.detail && e.detail.target && e.detail.target.id === "sysact-content") {
      bindCalendarControls();
      syncExportHref();
    }
  });

  bindCalendarControls();
  syncExportHref();
  bindReviewNoteForm();
})();
