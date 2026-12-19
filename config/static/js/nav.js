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

  // Show only for slow full-page form submissions (>200ms)
  document.addEventListener("submit", (e) => {
    if (e.defaultPrevented) return;
    const form = e.target;
    if (!(form instanceof HTMLFormElement)) return;
    if (form.target === "_blank" || form.hasAttribute("data-no-loader")) return;
    if (form.hasAttribute("hx-get") || form.hasAttribute("hx-post")) return;
    scheduleShow();
  });

  // Show only for slow same-origin link navigations (>200ms)
  document.addEventListener("click", (e) => {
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
    if (url.searchParams.get("export") === "csv" || url.pathname.indexOf("/labels/pdf") !== -1) {
      return;
    }
    scheduleShow();
  });

  // Clear immediately when returning via browser Back/Forward cache
  window.addEventListener("pageshow", hideLoader);
})();