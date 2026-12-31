/* SnapBox · shared nav behaviour (loaded on every page from app base).
   Uses event delegation so it keeps working after HTMX swaps.
   Feature overlays and page-specific behavior stay in their own scripts. */
(function () {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);

  /* ---------- Notification & User Profile popovers ---------- */
  function getCsrfToken() {
    try {
      const hxHeaders = JSON.parse(document.body.getAttribute("hx-headers") || "{}");
      return hxHeaders["X-CSRFToken"] || "";
    } catch (error) {
      return "";
    }
  }

  function clearNotifBadgesUI() {
    document.querySelectorAll("[data-notif-badge], #notif-badge").forEach((badge) => {
      badge.remove();
    });
    document.querySelectorAll("[data-notif-toggle], #notif-toggle-btn").forEach((btn) => {
      btn.setAttribute("aria-label", "Notifications");
      btn.setAttribute("data-has-unread", "false");
    });
  }

  function markNotificationsSeen(triggerBtn) {
    if (!triggerBtn) return;
    const hasUnread = triggerBtn.getAttribute("data-has-unread") === "true";
    const seenUrl = triggerBtn.getAttribute("data-seen-url");
    clearNotifBadgesUI();
    if (!hasUnread || !seenUrl) return;
    const csrfToken = getCsrfToken();
    fetch(seenUrl, {
      method: "POST",
      headers: csrfToken ? { "X-CSRFToken": csrfToken } : {},
      credentials: "same-origin",
    }).catch(() => {});
  }

  function closeAllNotifs(exceptWrap = null) {
    document.querySelectorAll(".nav-notif-wrap").forEach((wrap) => {
      if (wrap === exceptWrap) return;
      const btn = wrap.querySelector("[data-notif-toggle], #notif-toggle-btn");
      const pop = wrap.querySelector("[data-notif-popover], .notif-popover");
      if (pop) pop.hidden = true;
      if (btn) btn.setAttribute("aria-expanded", "false");
    });
  }

  function setNotif(open, triggerBtn = null) {
    const btn = triggerBtn || $("#notif-toggle-btn");
    const wrap = btn ? btn.closest(".nav-notif-wrap") : null;
    const pop = (wrap && wrap.querySelector("[data-notif-popover], .notif-popover")) || $("#notif-popover");
    if (!btn || !pop) {
      if (!open) closeAllNotifs();
      return;
    }
    if (open) {
      window.dispatchEvent(new CustomEvent("snapbox:modal:open", { detail: { source: "notifications" } }));
      setUserMenu(false);
      closeAllNotifs(wrap);
      pop.hidden = false;
      btn.setAttribute("aria-expanded", "true");
      markNotificationsSeen(btn);
    } else {
      pop.hidden = true;
      btn.setAttribute("aria-expanded", "false");
    }
  }

  function setUserMenu(open) {
    const btn = $("#user-menu-toggle-btn");
    const pop = $("#user-popover");
    if (!btn || !pop) return;
    if (open) {
      window.dispatchEvent(new CustomEvent("snapbox:modal:open", { detail: { source: "user-menu" } }));
      closeAllNotifs();
    }
    pop.hidden = !open;
    btn.setAttribute("aria-expanded", String(open));
  }

  /* ---------- Menu drawer ---------- */
  let drawerOpener = null;
  let previousOverflow = "";
  const desktopSidebar = window.matchMedia("(hover: hover) and (pointer: fine)");
  const sidebarStorageKey = "snapbox.sidebar.expanded";

  function setMenuButtonState(expanded) {
    const btn = $("#nav-menu-btn") || $("#menu-drawer-open");
    if (!btn) return;
    btn.setAttribute("aria-expanded", String(expanded));
    if (btn.id === "nav-menu-btn") {
      btn.setAttribute("aria-label", expanded ? "Collapse navigation menu" : "Expand navigation menu");
    }
  }

  function setDrawer(open) {
    const drawer = $("#activity-menu-drawer");
    if (!drawer) return;

    if (desktopSidebar.matches) {
      drawer.classList.toggle("is-expanded", open);
      document.documentElement.classList.toggle("menu-sidebar-expanded", open);
      setMenuButtonState(open);
      try {
        window.localStorage.setItem(sidebarStorageKey, String(open));
      } catch (error) {
        console.error("Unable to save the navigation sidebar state.", error);
      }
      return;
    }

    if (open) {
      window.dispatchEvent(new CustomEvent("snapbox:modal:open", { detail: { source: "menu-drawer" } }));
      drawerOpener = document.activeElement;
      previousOverflow = document.body.style.overflow;
    }
    drawer.classList.toggle("is-open", open);
    setMenuButtonState(open);
    document.body.style.overflow = open ? "hidden" : previousOverflow;
    if (open) {
      const first = $(".menu-drawer__panel a, .menu-drawer__panel button", drawer);
      if (first) first.focus();
    } else if (drawerOpener) {
      drawerOpener.focus();
      drawerOpener = null;
    }
  }

  const desktopDrawer = $("#activity-menu-drawer");
  if (desktopDrawer && desktopSidebar.matches) {
    const expanded = document.documentElement.classList.contains("menu-sidebar-expanded");
    desktopDrawer.classList.toggle("is-expanded", expanded);
    setMenuButtonState(expanded);
  }

  /* ---------- Clicks ---------- */
  document.addEventListener("click", function (e) {
    const t = e.target;

    // Bell toggle (desktop or mobile)
    const notifToggle = t.closest("[data-notif-toggle], #notif-toggle-btn");
    if (notifToggle) {
      const wrap = notifToggle.closest(".nav-notif-wrap");
      const pop = (wrap && wrap.querySelector("[data-notif-popover], .notif-popover")) || $("#notif-popover");
      setNotif(pop ? pop.hidden : false, notifToggle);
      return;
    }

    // "Clear all": remove badges, empty all popover lists, and persist in session
    const clearBtn = t.closest("[data-notif-clear], #notif-clear-btn");
    if (clearBtn) {
      clearNotifBadgesUI();
      document.querySelectorAll(".notif-popover__list").forEach((list) => {
        list.innerHTML = '<li><p class="notif-popover__empty">You\'re all caught up.</p></li>';
      });
      const clearUrl = clearBtn.getAttribute("data-clear-url");
      if (clearUrl) {
        const csrfToken = getCsrfToken();
        fetch(clearUrl, {
          method: "POST",
          headers: csrfToken ? { "X-CSRFToken": csrfToken } : {},
          credentials: "same-origin",
        }).catch(() => {});
      }
      closeAllNotifs();
      return;
    }

    // User profile popover toggle
    if (t.closest("#user-menu-toggle-btn")) {
      const pop = $("#user-popover");
      setUserMenu(pop ? pop.hidden : false);
      return;
    }

    // Close user popover after clicking an item inside it
    if (t.closest(".user-popover__item")) {
      setUserMenu(false);
    }

    // Click outside the popovers closes them
    if (!t.closest("[data-notif-popover], .notif-popover")) closeAllNotifs();
    if (!t.closest("#user-popover")) setUserMenu(false);

    // Drawer open / close
    const menuButton = t.closest("#nav-menu-btn, #menu-drawer-open");
    if (menuButton) {
      if (desktopSidebar.matches) {
        const drawer = $("#activity-menu-drawer");
        if (drawer) setDrawer(!drawer.classList.contains("is-expanded"));
      } else {
        const drawer = $("#activity-menu-drawer");
        if (drawer) setDrawer(!drawer.classList.contains("is-open"));
      }
      return;
    }
    if (t.closest("[data-close-drawer]")) {
      setDrawer(false);
      return;
    }
  });

  /* ---------- Keyboard ---------- */
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") {
      closeAllNotifs();
      setUserMenu(false);
      const drawer = $("#activity-menu-drawer");
      if (drawer && desktopSidebar.matches && drawer.classList.contains("is-expanded")) {
        setDrawer(false);
        const btn = $("#nav-menu-btn");
        if (btn) btn.focus();
      } else if (drawer && drawer.classList.contains("is-open")) {
        setDrawer(false);
      }
    }

    // Ctrl/Cmd + K focuses the nav search
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      const input = $("#activity-search-input");
      if (input) {
        e.preventDefault();
        input.focus();
        input.select();
      }
    }
  });

  /* ---------- Changing primary input: don't leave overlays open ---------- */
  window.matchMedia("(hover: none) and (pointer: coarse)").addEventListener("change", function () {
    closeAllNotifs();
    setUserMenu(false);
  });
})();

document.addEventListener("click", (event) => {
  const link = event.target.closest(".user-menu__link");
  if (!link) return;

  document.querySelectorAll(".user-menu__link.is-active").forEach((el) => {
    el.classList.remove("is-active");
  });
  link.classList.add("is-active");
});

/* ---------- SnapBox Splash Dissolve & >200ms Slow-Request Loader ---------- */
(function () {
  "use strict";

  const loader = document.getElementById("sb-loader");
  if (!loader) return;

  let delayTimer = null;
  let fadeTimer = null;
  let failsafeTimer = null;

  function clearTimers() {
    if (delayTimer) {
      window.clearTimeout(delayTimer);
      delayTimer = null;
    }
    if (fadeTimer) {
      window.clearTimeout(fadeTimer);
      fadeTimer = null;
    }
    if (failsafeTimer) {
      window.clearTimeout(failsafeTimer);
      failsafeTimer = null;
    }
  }

  function hideLoader() {
    clearTimers();
    document.documentElement.classList.remove("snapbox-splash-active");
    loader.classList.remove("is-visible", "is-fading");
    loader.hidden = true;
  }

  function scheduleShow() {
    // Lean mobile shell & touch devices use subtle top progress / skeletons instead of the blocking splash loader.
    if (
      document.documentElement.dataset.clientShell === "mobile" ||
      (window.matchMedia && window.matchMedia("(hover: none) and (pointer: coarse)").matches)
    ) {
      return;
    }
    clearTimers();
    delayTimer = window.setTimeout(() => {
      loader.hidden = false;
      loader.classList.remove("is-fading");
      loader.classList.add("is-visible");
      failsafeTimer = window.setTimeout(hideLoader, 10000);
    }, 200);
  }

  // One-time non-blocking session splash dissolve (0ms delay on page render)
  if (document.documentElement.classList.contains("snapbox-splash-active")) {
    try {
      sessionStorage.setItem("snapbox.splash.seen", "1");
    } catch (error) {
      // Ignore storage failures in private mode
    }
    loader.hidden = false;
    window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => {
        document.documentElement.classList.remove("snapbox-splash-active");
        loader.classList.add("is-fading");
        fadeTimer = window.setTimeout(hideLoader, 380);
      });
    });
  }

  // Show only for slow HTMX requests (>200ms)
  document.addEventListener("htmx:beforeRequest", scheduleShow);
  document.addEventListener("htmx:afterRequest", hideLoader);
  document.addEventListener("htmx:responseError", hideLoader);
  document.addEventListener("htmx:sendError", hideLoader);
  document.addEventListener("htmx:abort", hideLoader);

  // Show only for slow full-page form submissions (>200ms).
  // Use window bubble phase + microtask so late page scripts calling preventDefault() cancel the loader.
  window.addEventListener("submit", (e) => {
    if (e.defaultPrevented) return;
    const form = e.target;
    if (!(form instanceof HTMLFormElement)) return;
    if (form.target === "_blank" || form.hasAttribute("data-no-loader")) return;
    if (form.hasAttribute("hx-get") || form.hasAttribute("hx-post")) return;
    Promise.resolve().then(() => {
      if (!e.defaultPrevented) scheduleShow();
    });
  });

  // Show only for slow same-origin link navigations (>200ms).
  window.addEventListener("click", (e) => {
    if (
      e.defaultPrevented ||
      e.button !== 0 ||
      e.metaKey ||
      e.ctrlKey ||
      e.shiftKey ||
      e.altKey
    ) {
      return;
    }
    const link = e.target.closest("a[href]");
    if (!link) return;
    if (
      link.target === "_blank" ||
      link.hasAttribute("download") ||
      link.hasAttribute("data-inline-panel-target") ||
      link.hasAttribute("data-no-loader") ||
      link.hasAttribute("hx-get") ||
      link.hasAttribute("hx-post")
    ) {
      return;
    }
    const rawHref = link.getAttribute("href") || "";
    if (!rawHref || rawHref.startsWith("#") || rawHref.startsWith("mailto:") || rawHref.startsWith("tel:")) {
      return;
    }
    let url;
    try {
      url = new URL(link.href, window.location.origin);
    } catch (error) {
      return;
    }
    if (url.origin !== window.location.origin) return;
    if (
      url.pathname === window.location.pathname &&
      url.search === window.location.search &&
      url.hash
    ) {
      return;
    }
    if (url.searchParams.get("export") === "csv" || url.pathname.indexOf("/labels/pdf") !== -1) {
      return;
    }
    Promise.resolve().then(() => {
      if (!e.defaultPrevented) scheduleShow();
    });
  });

  // Clear immediately when returning via browser Back/Forward cache
  window.addEventListener("pageshow", hideLoader);
})();

/* ---------- Desktop Menu Drawer · Manage Categories (DB-backed) ---------- */
(function () {
  "use strict";

  function getCsrfToken() {
    try {
      const headers = JSON.parse(document.body.getAttribute("hx-headers") || "{}");
      return headers["X-CSRFToken"] || "";
    } catch (error) {
      return "";
    }
  }

  function formatAssetCount(count) {
    const n = Number(count || 0);
    return n + " asset" + (n === 1 ? "" : "s");
  }

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text == null ? "" : String(text);
    return div.innerHTML;
  }

  function categoryRequest(url, method, payload) {
    const headers = {
      "X-CSRFToken": getCsrfToken(),
      "Accept": "application/json",
    };
    const options = { method, headers, credentials: "same-origin" };
    if (payload !== undefined) {
      headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(payload);
    }
    return fetch(url, options).then((resp) =>
      resp.json().catch(() => ({})).then((data) => {
        if (!resp.ok) throw new Error(data.error || "Unable to save category change.");
        return data;
      })
    );
  }

  function updateCount(panel) {
    const table = panel.querySelector("#inline-categories-table tbody");
    const countEl = panel.querySelector("#inline-categories-count");
    if (!table || !countEl) return;
    countEl.textContent = String(table.querySelectorAll("tr[data-category-id]").length);
  }

  function filterRows(panel) {
    const search = panel.querySelector("#inline-categories-search");
    const table = panel.querySelector("#inline-categories-table tbody");
    if (!table) return;
    const q = (search ? search.value : "").trim().toLowerCase();
    table.querySelectorAll("tr[data-category-id]").forEach((row) => {
      const hay = (row.dataset.search || "").toLowerCase();
      row.hidden = q !== "" && !hay.includes(q);
    });
  }

  function buildRow(cat) {
    const tr = document.createElement("tr");
    tr.dataset.categoryId = String(cat.id);
    tr.dataset.detailUrl = cat.detail_url || `/assets/categories/${cat.id}/`;
    tr.dataset.name = cat.name;
    tr.dataset.desc = cat.description || "";
    tr.dataset.assets = String(cat.asset_count || 0);
    tr.dataset.search = (cat.search || `${cat.name} ${cat.description || ""}`).trim().toLowerCase();
    tr.innerHTML =
      `<td><strong class="inline-locations__title">${escapeHtml(cat.name)}</strong></td>` +
      `<td class="inline-settings__muted">${escapeHtml(cat.description || "—")}</td>` +
      `<td>${formatAssetCount(cat.asset_count)}</td>` +
      `<td class="inline-locations__col-actions"><div class="inline-locations__actions">` +
      `<button type="button" class="inline-locations__icon-btn" data-inline-edit-category title="Edit category" aria-label="Edit ${escapeHtml(cat.name)}">` +
      `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2v-6"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg></button>` +
      `<button type="button" class="inline-locations__icon-btn" data-inline-delete-category title="Delete category" aria-label="Delete ${escapeHtml(cat.name)}">` +
      `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16"/><path d="M9 7V4.5A1.5 1.5 0 0 1 10.5 3h3A1.5 1.5 0 0 1 15 4.5V7"/><path d="M6.5 7l1 12.5A1.5 1.5 0 0 0 9 21h6a1.5 1.5 0 0 0 1.5-1.5L17.5 7"/><line x1="10" y1="11" x2="10" y2="17"/><line x1="14" y1="11" x2="14" y2="17"/></svg></button>` +
      `</div></td>`;
    return tr;
  }

  document.addEventListener("input", (event) => {
    if (!event.target.matches("#inline-categories-search")) return;
    const panel = event.target.closest("#inline-categories-panel");
    if (panel) filterRows(panel);
  });

  document.addEventListener("click", (event) => {
    const panel = event.target.closest("#inline-categories-panel");
    if (!panel) return;
    const apiUrl = panel.getAttribute("data-categories-url") || "/assets/categories/";
    const tbody = panel.querySelector("#inline-categories-table tbody");

    if (event.target.closest("#inline-add-category-btn")) {
      const name = window.prompt("Enter new category name:");
      if (!name || !name.trim()) return;
      const description = window.prompt("Enter category description (optional):");
      if (description === null) return;
      categoryRequest(apiUrl, "POST", { name: name.trim(), description: description.trim() })
        .then((data) => {
          if (!tbody) return;
          const empty = tbody.querySelector("[data-inline-categories-empty]");
          if (empty) empty.remove();
          tbody.appendChild(buildRow(data.category));
          updateCount(panel);
          filterRows(panel);
        })
        .catch((err) => window.alert(err.message));
      return;
    }

    const row = event.target.closest("tr[data-category-id]");
    if (!row) return;
    const detailUrl = row.dataset.detailUrl;
    if (!detailUrl) return;

    if (event.target.closest("[data-inline-edit-category]")) {
      const name = window.prompt("Category name:", row.dataset.name || "");
      if (!name || !name.trim()) return;
      const description = window.prompt("Category description (optional):", row.dataset.desc || "");
      if (description === null) return;
      categoryRequest(detailUrl, "PATCH", { name: name.trim(), description: description.trim() })
        .then((data) => {
          const cat = data.category;
          const updated = buildRow(cat);
          row.replaceWith(updated);
          filterRows(panel);
        })
        .catch((err) => window.alert(err.message));
    } else if (event.target.closest("[data-inline-delete-category]")) {
      const catName = row.dataset.name || "Category";
      const assetsCount = parseInt(row.dataset.assets || "0", 10);
      if (assetsCount > 0) {
        window.alert(`Cannot delete ${catName} because ${formatAssetCount(assetsCount)} still use it.`);
        return;
      }
      if (!window.confirm(`Delete ${catName}?`)) return;
      categoryRequest(detailUrl, "DELETE")
        .then(() => {
          row.remove();
          if (tbody && !tbody.querySelector("tr[data-category-id]")) {
            const tr = document.createElement("tr");
            tr.setAttribute("data-inline-categories-empty", "");
            tr.innerHTML = '<td colspan="4" class="inline-settings__muted">No categories recorded yet.</td>';
            tbody.appendChild(tr);
          }
          updateCount(panel);
        })
        .catch((err) => window.alert(err.message));
    }
  });
})();

/* ---------- Mobile Field Custody Tab & Hidden Filter Input Sync ---------- */
(function () {
  "use strict";

  function syncFieldCustodyTabs() {
    const listEl = document.getElementById("field-custody-list");
    const shell = document.querySelector("[data-field-custody]");
    if (!shell) return;

    let activeTab = listEl ? listEl.getAttribute("data-active-tab") || "" : "";
    if (!activeTab) {
      try {
        activeTab = new URL(window.location.href).searchParams.get("tab") || "";
      } catch (_) {
        activeTab = "";
      }
    }
    if (!activeTab) return;

    shell.querySelectorAll(".field-tab[data-custody-tab]").forEach((tabEl) => {
      const isMatch = tabEl.getAttribute("data-custody-tab") === activeTab;
      tabEl.classList.toggle("is-active", isMatch);
      if (isMatch) {
        tabEl.setAttribute("aria-current", "page");
      } else {
        tabEl.removeAttribute("aria-current");
      }
    });

    const hiddenTabInput = shell.querySelector('.field-lookup-form input[name="tab"]');
    if (hiddenTabInput) {
      hiddenTabInput.value = activeTab;
    }
  }

  function syncMobileAlertTabs() {
    const listEl = document.getElementById("mobile-admin-alert-list");
    const shell = document.querySelector("[data-admin-alerts-mobile]");
    if (!shell) return;

    let activeState = listEl ? listEl.getAttribute("data-active-state") || "" : "";
    if (!activeState) {
      try {
        activeState = new URL(window.location.href).searchParams.get("state") || "";
      } catch (_) {
        activeState = "";
      }
    }
    if (!activeState) return;

    shell.querySelectorAll(".field-tab[data-alert-state]").forEach((tabEl) => {
      const isMatch = tabEl.getAttribute("data-alert-state") === activeState;
      tabEl.classList.toggle("is-active", isMatch);
      if (isMatch) {
        tabEl.setAttribute("aria-current", "page");
      } else {
        tabEl.removeAttribute("aria-current");
      }
    });
  }

  document.addEventListener("htmx:afterSwap", syncFieldCustodyTabs);
  document.addEventListener("htmx:afterSwap", syncMobileAlertTabs);
  window.addEventListener("snapbox:fragment-mounted", syncFieldCustodyTabs);
  window.addEventListener("snapbox:fragment-mounted", syncMobileAlertTabs);
})();