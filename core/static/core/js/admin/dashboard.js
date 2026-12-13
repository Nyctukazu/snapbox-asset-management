/* Admin Dashboard: session countdown, activity filter chips, and attention item actions. */
(function () {
  "use strict";

  function syncDividers(container, itemSelector, dividerSelector) {
    if (!container) return;
    var items = Array.prototype.slice.call(container.querySelectorAll(itemSelector));
    var dividers = Array.prototype.slice.call(container.querySelectorAll(dividerSelector));

    dividers.forEach(function (div) {
      div.hidden = true;
    });

    var visibleItems = items.filter(function (item) {
      return !item.hidden;
    });

    for (var i = 0; i < visibleItems.length - 1; i++) {
      var next = visibleItems[i].nextElementSibling;
      while (next && !next.matches(dividerSelector) && !next.matches(itemSelector)) {
        next = next.nextElementSibling;
      }
      if (next && next.matches(dividerSelector)) {
        next.hidden = false;
      }
    }
  }

  /* ---------- Admin session countdown ---------- */
  var sessionBox = document.querySelector(".admin-session[data-expires-at]");
  if (sessionBox) {
    var expiresIso = sessionBox.getAttribute("data-expires-at");
    var expiresMs = expiresIso ? Date.parse(expiresIso) : NaN;
    var headerTimer = sessionBox.querySelector(".admin-session__timer");
    var kpiTimeout = document.querySelector("[data-admin-timeout]");

    if (!Number.isNaN(expiresMs)) {
      var updateCountdown = function () {
        var diffSec = Math.max(0, Math.floor((expiresMs - Date.now()) / 1000));
        var mins = String(Math.floor(diffSec / 60)).padStart(2, "0");
        var secs = String(diffSec % 60).padStart(2, "0");
        var formatted = mins + ":" + secs;

        if (headerTimer) headerTimer.textContent = formatted;
        if (kpiTimeout) kpiTimeout.textContent = "Timeout in " + formatted;
      };

      updateCountdown();
      window.setInterval(updateCountdown, 1000);
    }
  }

  /* ---------- Recent activity filter chips ---------- */
  var filterBtns = document.querySelectorAll("[data-activity-filter]");
  var activityList = document.querySelector("[data-activity-list]");

  filterBtns.forEach(function (btn) {
    btn.addEventListener("click", function () {
      var filter = btn.getAttribute("data-activity-filter");

      filterBtns.forEach(function (other) {
        var active = other === btn;
        other.classList.toggle("is-active", active);
        other.setAttribute("aria-pressed", active ? "true" : "false");
      });

      if (!activityList) return;
      activityList.querySelectorAll("[data-activity-category]").forEach(function (item) {
        var category = item.getAttribute("data-activity-category");
        item.hidden = filter !== "all" && category !== filter;
      });

      syncDividers(activityList, "[data-activity-category]", "[data-activity-divider]");
    });
  });

  /* ---------- Needs attention item actions ---------- */
  var attentionList = document.querySelector("[data-attention-list]");
  var openCountBadge = document.querySelector("[data-open-count]");
  var emptyMsg = document.querySelector("[data-attention-empty]");

  if (attentionList) {
    attentionList.addEventListener("click", function (event) {
      var actionBtn = event.target.closest("[data-attention-action]");
      if (!actionBtn) return;

      var item = actionBtn.closest("[data-attention-item]");
      if (!item) return;

      item.hidden = true;
      syncDividers(attentionList, "[data-attention-item]", "[data-attention-divider]");

      var remaining = attentionList.querySelectorAll("[data-attention-item]:not([hidden])").length;
      if (openCountBadge) {
        openCountBadge.textContent = remaining + " open";
      }
      if (emptyMsg) {
        emptyMsg.hidden = remaining > 0;
      }
    });
  }
})();
