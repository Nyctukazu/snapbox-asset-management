/* Global Admin Mode backend-synced session countdown across all admin pages. */
(function () {
  "use strict";

  var sessionBox = document.querySelector(".admin-session[data-status-url]");
  if (!sessionBox) return;

  var headerTimer = sessionBox.querySelector(".admin-session__timer");
  var kpiTimeout = document.querySelector("[data-admin-timeout]");
  var statusUrl = sessionBox.getAttribute("data-status-url") || "";
  var enterUrl = sessionBox.getAttribute("data-enter-url") || "/accounts/admin/enter/";
  var rawRemaining = parseInt(sessionBox.getAttribute("data-remaining-seconds") || "", 10);
  var remainingSeconds = Number.isFinite(rawRemaining) ? Math.max(0, rawRemaining) : 0;

  if (Number.isNaN(rawRemaining)) {
    var expiresIso = sessionBox.getAttribute("data-expires-at") || "";
    var expiresMs = expiresIso ? Date.parse(expiresIso) : NaN;
    if (!Number.isNaN(expiresMs)) {
      remainingSeconds = Math.max(0, Math.floor((expiresMs - Date.now()) / 1000));
    }
  }

  var lastTickAt = Date.now();
  var syncing = false;
  var redirected = false;
  var lastZeroSyncAt = 0;

  function formatMMSS(totalSec) {
    var clamped = Math.max(0, Math.floor(totalSec));
    var mins = String(Math.floor(clamped / 60)).padStart(2, "0");
    var secs = String(clamped % 60).padStart(2, "0");
    return mins + ":" + secs;
  }

  function renderCountdown() {
    var formatted = formatMMSS(remainingSeconds);
    if (headerTimer) {
      headerTimer.textContent = formatted;
      headerTimer.classList.toggle("is-warning", remainingSeconds > 0 && remainingSeconds <= 120);
    }
    if (kpiTimeout) {
      kpiTimeout.textContent = "Timeout in " + formatted;
    }
  }

  function handleExpired(redirectTarget) {
    if (redirected) return;
    redirected = true;
    window.location.assign(redirectTarget || enterUrl);
  }

  function syncWithBackend() {
    if (!statusUrl || syncing || redirected) return;
    syncing = true;

    fetch(statusUrl, {
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
      redirect: "manual",
      headers: {
        "X-Requested-With": "XMLHttpRequest",
      },
    })
      .then(function (resp) {
        if (
          resp.type === "opaqueredirect" ||
          resp.redirected ||
          resp.status === 401 ||
          resp.status === 403
        ) {
          handleExpired(enterUrl);
          return null;
        }
        var contentType = (resp.headers.get("Content-Type") || "").toLowerCase();
        if (!contentType.includes("application/json")) {
          handleExpired(enterUrl);
          return null;
        }
        if (!resp.ok) return null;
        return resp.json();
      })
      .then(function (data) {
        if (!data) return;
        if (!data.active) {
          remainingSeconds = 0;
          renderCountdown();
          handleExpired(data.redirect_url);
          return;
        }
        if (typeof data.remaining_seconds === "number") {
          remainingSeconds = Math.max(0, Math.floor(data.remaining_seconds));
          lastTickAt = Date.now();
          renderCountdown();
        }
      })
      .catch(function () {
        // Ignore transient network hiccups; local tick keeps running until next sync.
      })
      .finally(function () {
        syncing = false;
      });
  }

  renderCountdown();
  syncWithBackend();

  window.setInterval(function () {
    var nowMs = Date.now();
    var elapsedSec = Math.floor((nowMs - lastTickAt) / 1000);
    if (elapsedSec <= 0) return;

    lastTickAt += elapsedSec * 1000;
    remainingSeconds = Math.max(0, remainingSeconds - elapsedSec);
    renderCountdown();

    if (remainingSeconds <= 0 && nowMs - lastZeroSyncAt >= 10000) {
      lastZeroSyncAt = nowMs;
      syncWithBackend();
    }
  }, 1000);

  // Periodically resync from backend DB AdminSession without sliding expiration.
  window.setInterval(syncWithBackend, 30000);

  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") {
      syncWithBackend();
    }
  });
})();
