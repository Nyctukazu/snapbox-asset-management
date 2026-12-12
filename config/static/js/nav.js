/* SnapBox · shared nav behaviour (loaded on every page from app base).
   Uses event delegation so it keeps working after HTMX swaps.
   Page-specific code (scanner modal, date strip, etc.) stays in each page's JS. */
(function () {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);

  /* ---------- Notification popover ---------- */
  function setNotif(open) {
    const btn = $("#notif-toggle-btn");
    const pop = $("#notif-popover");
    if (!btn || !pop) return;
    pop.hidden = !open;
    btn.setAttribute("aria-expanded", String(open));
  }

  /* ---------- Menu drawer ---------- */
  let drawerOpener = null;

  function setDrawer(open) {
    const drawer = $("#activity-menu-drawer");
    const btn = $("#nav-menu-btn") || $("#menu-drawer-open");
    if (!drawer) return;
    drawer.hidden = !open;
    if (btn) btn.setAttribute("aria-expanded", String(open));
    document.body.style.overflow = open ? "hidden" : "";
    if (open) {
      drawerOpener = document.activeElement;
      const first = $(".menu-drawer__panel a, .menu-drawer__panel button", drawer);
      if (first) first.focus();
    } else if (drawerOpener) {
      drawerOpener.focus();
      drawerOpener = null;
    }
  }

  /* ---------- Clicks ---------- */
  document.addEventListener("click", function (e) {
    const t = e.target;

    // Bell toggle
    if (t.closest("#notif-toggle-btn")) {
      const pop = $("#notif-popover");
      setNotif(pop ? pop.hidden : false);
      return;
    }

    // "Mark read": hide the badge now; persist on the server later
    // (TODO: replace with hx-post to a notifications endpoint)
    if (t.closest("#notif-clear-btn")) {
      const badge = $("#notif-badge");
      if (badge) badge.remove();
      setNotif(false);
      return;
    }

    // Click outside the popover closes it
    if (!t.closest("#notif-popover")) setNotif(false);

    // Drawer open / close
    if (t.closest("#nav-menu-btn, #menu-drawer-open")) {
      setDrawer(true);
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
      setNotif(false);
      const drawer = $("#activity-menu-drawer");
      if (drawer && !drawer.hidden) setDrawer(false);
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
    setNotif(false);
  });
})();