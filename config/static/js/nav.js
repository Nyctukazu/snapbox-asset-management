/* SnapBox · shared nav behaviour (loaded on every page from app base).
   Uses event delegation so it keeps working after HTMX swaps.
   Feature overlays and page-specific behavior stay in their own scripts. */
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

    // Bell toggle
    if (t.closest("#notif-toggle-btn")) {
      const pop = $("#notif-popover");
      setNotif(pop ? pop.hidden : false);
      return;
    }

    // "Clear all": remove badge, empty list, and persist in session
    const clearBtn = t.closest("#notif-clear-btn");
    if (clearBtn) {
      const badge = $("#notif-badge");
      if (badge) badge.remove();
      const toggleBtn = $("#notif-toggle-btn");
      if (toggleBtn) toggleBtn.setAttribute("aria-label", "Notifications");
      const list = $("#notif-popover .notif-popover__list");
      if (list) {
        list.innerHTML = '<li><p class="notif-popover__empty">You\'re all caught up.</p></li>';
      }
      const clearUrl = clearBtn.getAttribute("data-clear-url");
      if (clearUrl) {
        let csrfToken = "";
        try {
          const hxHeaders = JSON.parse(document.body.getAttribute("hx-headers") || "{}");
          csrfToken = hxHeaders["X-CSRFToken"] || "";
        } catch (error) {
          csrfToken = "";
        }
        fetch(clearUrl, {
          method: "POST",
          headers: csrfToken ? { "X-CSRFToken": csrfToken } : {},
          credentials: "same-origin",
        }).catch(() => {});
      }
      setNotif(false);
      return;
    }

    // Click outside the popover closes it
    if (!t.closest("#notif-popover")) setNotif(false);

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
      setNotif(false);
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
    setNotif(false);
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