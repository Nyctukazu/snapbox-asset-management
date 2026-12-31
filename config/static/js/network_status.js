/* SnapBox · Network Status Banner, Read-Only Offline Guard & Logout Cache Cleanup */
(() => {
  "use strict";

  const banner = document.getElementById("sb-network-banner");
  const badge = document.getElementById("sb-network-badge");
  const message = document.getElementById("sb-network-message");
  const queueCountEl = document.getElementById("sb-network-queue-count");
  const syncBtn = document.getElementById("sb-network-sync-btn");

  const OFFLINE_META_KEY = "snapbox_offline_meta_v1";

  let lastQueueStats = { pending: 0, conflicts: 0, rejected: 0, total: 0, syncing: false };
  let transientDegraded = false;
  let degradedTimer = null;

  function isSlowConnection() {
    const conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
    if (!conn) return false;
    if (conn.saveData) return true;
    return conn.effectiveType === "slow-2g" || conn.effectiveType === "2g";
  }

  function setOfflineFormsGuard(isOffline) {
    document.querySelectorAll('form[method="post" i]').forEach((form) => {
      if (form.closest("#scanner-overlay")) return;
      if ((form.getAttribute("action") || "").includes("/logout")) return;
      form.querySelectorAll('button[type="submit"], button:not([type]), input[type="submit"]').forEach((btn) => {
        if (isOffline) {
          if (!btn.disabled && btn.dataset.offlineDisabled !== "1") {
            btn.dataset.offlineDisabled = "1";
            btn.disabled = true;
          }
        } else if (btn.dataset.offlineDisabled === "1") {
          delete btn.dataset.offlineDisabled;
          btn.disabled = false;
        }
      });
    });
  }

  function renderBanner() {
    const isOffline = navigator.onLine === false;
    const isDegraded = !isOffline && (transientDegraded || isSlowConnection());
    const state = isOffline ? "offline" : isDegraded ? "degraded" : "online";
    document.documentElement.dataset.networkState = state;

    setOfflineFormsGuard(isOffline);

    if (!banner || !badge || !message) return;

    const { pending, conflicts, rejected, syncing } = lastQueueStats;
    const attention = conflicts + rejected;

    banner.classList.remove("is-offline", "is-degraded", "is-syncing", "is-pending");

    if (isOffline) {
      banner.hidden = false;
      banner.classList.add("is-offline");
      badge.textContent = "Offline";
      message.textContent =
        "Read-only mode for cached pages. QR scans queue locally for sync.";
    } else if (syncing) {
      banner.hidden = false;
      banner.classList.add("is-syncing");
      badge.textContent = "Syncing";
      message.textContent = "Replaying queued scanner actions in order...";
    } else if (conflicts > 0 || rejected > 0) {
      banner.hidden = false;
      banner.classList.add("is-pending");
      badge.textContent = conflicts > 0 ? "Conflict (409)" : "Action needed";
      message.textContent =
        conflicts > 0
          ? `${conflicts} queued scan${conflicts === 1 ? "" : "s"} need manual conflict review in the scanner.`
          : `${rejected} queued scan${rejected === 1 ? "" : "s"} rejected by server checks. Review in scanner.`;
    } else if (pending > 0) {
      banner.hidden = false;
      banner.classList.add("is-pending");
      badge.textContent = "Pending sync";
      message.textContent = `${pending} scan${pending === 1 ? "" : "s"} queued locally and waiting to sync.`;
    } else if (isDegraded) {
      banner.hidden = false;
      banner.classList.add("is-degraded");
      badge.textContent = "Slow signal";
      message.textContent = "Connection is weak. Scans will queue safely if requests time out.";
    } else {
      banner.hidden = true;
    }

    if (queueCountEl) {
      if (pending > 0 || attention > 0) {
        const parts = [];
        if (pending > 0) parts.push(`${pending} pending`);
        if (conflicts > 0) parts.push(`${conflicts} conflict`);
        if (rejected > 0) parts.push(`${rejected} rejected`);
        queueCountEl.textContent = parts.join(" · ");
        queueCountEl.hidden = false;
      } else {
        queueCountEl.textContent = "";
        queueCountEl.hidden = true;
      }
    }

    if (syncBtn) {
      syncBtn.hidden = isOffline || pending === 0 || syncing;
    }

    // Mirror state into mobile field companion sync pills & cards (never color-only).
    const fieldTone = isOffline
      ? "offline"
      : syncing
      ? "syncing"
      : conflicts > 0 || rejected > 0 || pending > 0
      ? "pending"
      : isDegraded
      ? "degraded"
      : "online";
    const fieldLabel = isOffline
      ? "Offline"
      : syncing
      ? "Syncing"
      : conflicts > 0
      ? `${conflicts} conflict`
      : rejected > 0
      ? `${rejected} rejected`
      : pending > 0
      ? "Pending sync"
      : isDegraded
      ? "Slow signal"
      : "Online";
    const fieldMsg = isOffline
      ? "Read-only mode. Scans queue locally until you reconnect."
      : syncing
      ? "Replaying queued scanner actions sequentially…"
      : conflicts > 0
      ? `${conflicts} conflict(s) (409) need manual review in the scanner.`
      : rejected > 0
      ? `${rejected} queued item(s) rejected by server checks.`
      : pending > 0
      ? `${pending} scan${pending === 1 ? "" : "s"} waiting to sync.`
      : isDegraded
      ? "Weak signal. Scans queue safely if requests time out."
      : "All queued actions are synced.";

    document.querySelectorAll("[data-field-sync-status]").forEach((el) => {
      el.dataset.fieldSyncStatus = fieldTone;
      el.classList.remove(
        "is-online",
        "is-offline",
        "is-degraded",
        "is-pending",
        "is-syncing",
        "field-badge--ok",
        "field-badge--warn",
        "field-badge--danger"
      );
      if (el.classList.contains("field-badge")) {
        el.classList.add(
          fieldTone === "offline" || conflicts > 0 || rejected > 0
            ? "field-badge--danger"
            : fieldTone === "pending" || fieldTone === "degraded"
            ? "field-badge--warn"
            : "field-badge--ok"
        );
      } else {
        el.classList.add(`is-${fieldTone}`);
      }
      if (el.hasAttribute("aria-label")) {
        el.setAttribute("aria-label", `Sync status: ${fieldLabel}`);
      }
    });
    document.querySelectorAll("[data-field-sync-label]").forEach((el) => {
      el.textContent = fieldLabel;
    });
    document.querySelectorAll("[data-field-sync-message]").forEach((el) => {
      el.textContent = fieldMsg;
    });
    document.querySelectorAll("[data-field-sync-count]").forEach((el) => {
      const totalAttention = pending + conflicts + rejected;
      el.textContent = String(totalAttention);
      if (el.closest(".field-sync-pill")) {
        el.hidden = totalAttention === 0;
      }
    });
    document.querySelectorAll("button[data-field-sync-btn].field-btn").forEach((btn) => {
      btn.hidden = isOffline || pending === 0 || syncing;
    });
  }

  function flagTransientDegraded() {
    transientDegraded = true;
    if (degradedTimer) window.clearTimeout(degradedTimer);
    degradedTimer = window.setTimeout(() => {
      transientDegraded = false;
      renderBanner();
    }, 15000);
    renderBanner();
  }

  if (syncBtn) {
    syncBtn.addEventListener("click", () => {
      if (window.SnapBoxOfflineQueue && typeof window.SnapBoxOfflineQueue.replayAll === "function") {
        window.SnapBoxOfflineQueue.replayAll({ force: true });
      }
    });
  }

  document.addEventListener("click", (event) => {
    const fieldSyncBtn = event.target.closest("[data-field-sync-btn]");
    if (!fieldSyncBtn) return;
    if (lastQueueStats.pending > 0 && navigator.onLine !== false) {
      if (window.SnapBoxOfflineQueue && typeof window.SnapBoxOfflineQueue.replayAll === "function") {
        window.SnapBoxOfflineQueue.replayAll({ force: true });
      }
    }
  });

  window.addEventListener("online", () => {
    transientDegraded = false;
    renderBanner();
  });
  window.addEventListener("offline", renderBanner);

  const conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
  if (conn && typeof conn.addEventListener === "function") {
    conn.addEventListener("change", renderBanner);
  }

  document.addEventListener("htmx:sendError", flagTransientDegraded);
  document.addEventListener("htmx:timeout", flagTransientDegraded);
  document.addEventListener("htmx:afterSettle", () => {
    setOfflineFormsGuard(navigator.onLine === false);
  });
  window.addEventListener("snapbox:fragment-mounted", () => {
    setOfflineFormsGuard(navigator.onLine === false);
  });

  window.addEventListener("snapbox:network-degraded", flagTransientDegraded);
  window.addEventListener("snapbox:queue-changed", (event) => {
    const detail = (event && event.detail) || {};
    lastQueueStats = {
      pending: detail.pending || 0,
      conflicts: detail.conflicts || 0,
      rejected: detail.rejected || 0,
      total: detail.total || 0,
      syncing: Boolean(detail.syncing),
    };
    renderBanner();
  });

  // Clear cached authenticated pages & offline metadata on logout or Admin Mode exit.
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!form || !form.getAttribute) return;
    const action = form.getAttribute("action") || "";
    const isLogout = action.includes("/logout");
    const isAdminExit = action.includes("/admin/exit");
    if (!isLogout && !isAdminExit) return;
    if (isLogout) {
      try {
        window.localStorage.removeItem(OFFLINE_META_KEY);
      } catch (_) {
        // Ignore storage errors on logout
      }
    }
    if (navigator.serviceWorker && navigator.serviceWorker.controller) {
      navigator.serviceWorker.controller.postMessage({ type: "CLEAR_PAGE_CACHE" });
    }
  });

  renderBanner();
})();
