(function () {
  const searchInput = document.getElementById("activity-search-input");
  const notifBtn = document.getElementById("notif-toggle-btn");
  const notifPopover = document.getElementById("notif-popover");
  const notifClearBtn = document.getElementById("notif-clear-btn");
  const notifBadge = document.getElementById("notif-badge");
  const menuOpenBtn = document.getElementById("menu-drawer-open");
  const menuDrawer = document.getElementById("activity-menu-drawer");
  const modalRoot = document.getElementById("activity-modal-root");
  const scannerBtn = document.getElementById("scanner-fab-btn");
  const scannerModal = document.getElementById("scanner-modal");
  const scannerForm = document.getElementById("scanner-lookup-form");
  const scannerCodeInput = document.getElementById("scanner-code-input");

  function triggerSearch(value) {
    if (!searchInput) return;
    searchInput.value = value;
    searchInput.focus();
    searchInput.dispatchEvent(new Event("search", { bubbles: true }));
  }

  function selectDatePill(pill) {
    const strip = pill.closest(".date-strip");
    if (!strip) return;
    const pickedIdx = Number(pill.dataset.index);
    strip.querySelectorAll(".date-pill").forEach(function (p) {
      const idx = Number(p.dataset.index);
      const dist = Math.min(Math.abs(idx - pickedIdx), 2);
      p.dataset.distance = String(dist);
      p.classList.toggle("is-selected", dist === 0);
      p.setAttribute("aria-pressed", dist === 0 ? "true" : "false");
    });

    const dateInput = document.getElementById("activity-date-input");
    if (dateInput && pill.dataset.date) {
      dateInput.value = pill.dataset.date;
    }

    const pickedBadge = document.getElementById("selected-date-pill");
    if (pickedBadge && pill.dataset.dateLabel) {
      pickedBadge.textContent = pill.dataset.dateLabel;
      pickedBadge.classList.remove("is-updating");
      void pickedBadge.offsetWidth;
      pickedBadge.classList.add("is-updating");
      setTimeout(function () {
        pickedBadge.classList.remove("is-updating");
      }, 240);
    }
  }

  function openScannerModal() {
    if (!scannerModal) return;
    scannerModal.hidden = false;
    if (scannerCodeInput) {
      scannerCodeInput.focus();
      scannerCodeInput.select();
    }
  }

  // Cmd+K / Ctrl+K focuses search, Escape closes overlays, Left/Right moves date pills
  document.addEventListener("keydown", function (e) {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      if (searchInput) {
        e.preventDefault();
        searchInput.focus();
        searchInput.select();
      }
      return;
    }

    if (e.key === "Escape") {
      if (modalRoot) modalRoot.innerHTML = "";
      if (notifPopover) {
        notifPopover.hidden = true;
        if (notifBtn) notifBtn.setAttribute("aria-expanded", "false");
      }
      if (menuDrawer) {
        menuDrawer.hidden = true;
        if (menuOpenBtn) menuOpenBtn.setAttribute("aria-expanded", "false");
      }
      if (scannerModal) scannerModal.hidden = true;
      return;
    }

    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    const activePill = document.activeElement && document.activeElement.closest(".date-pill");
    if (!activePill) return;
    const strip = activePill.closest(".date-strip");
    if (!strip) return;
    const pills = Array.from(strip.querySelectorAll(".date-pill"));
    const idx = pills.indexOf(activePill);
    const nextIdx = e.key === "ArrowLeft" ? idx - 1 : idx + 1;
    if (nextIdx >= 0 && nextIdx < pills.length) {
      e.preventDefault();
      pills[nextIdx].focus();
      pills[nextIdx].click();
    }
  });

  // Notifications popover
  if (notifBtn && notifPopover) {
    notifBtn.addEventListener("click", function (e) {
      e.stopPropagation();
      const willOpen = notifPopover.hidden;
      notifPopover.hidden = !willOpen;
      notifBtn.setAttribute("aria-expanded", String(willOpen));
    });
    document.addEventListener("click", function (e) {
      if (!notifPopover.hidden && !notifPopover.contains(e.target) && !notifBtn.contains(e.target)) {
        notifPopover.hidden = true;
        notifBtn.setAttribute("aria-expanded", "false");
      }
    });
  }

  if (notifClearBtn) {
    notifClearBtn.addEventListener("click", function () {
      if (notifBadge) notifBadge.hidden = true;
      if (notifPopover) {
        notifPopover.hidden = true;
        if (notifBtn) notifBtn.setAttribute("aria-expanded", "false");
      }
    });
  }

  // Menu drawer
  if (menuOpenBtn && menuDrawer) {
    menuOpenBtn.addEventListener("click", function () {
      menuDrawer.hidden = false;
      menuOpenBtn.setAttribute("aria-expanded", "true");
    });
    menuDrawer.addEventListener("click", function (e) {
      if (e.target.hasAttribute("data-close-drawer")) {
        menuDrawer.hidden = true;
        menuOpenBtn.setAttribute("aria-expanded", "false");
      }
    });
  }

  // Scanner modal (desktop FAB + mobile bottom-nav scan button)
  if (scannerBtn) {
    scannerBtn.addEventListener("click", openScannerModal);
  }

  if (scannerModal) {
    scannerModal.addEventListener("click", function (e) {
      if (e.target.hasAttribute("data-close-scanner") || e.target === scannerModal) {
        scannerModal.hidden = true;
      }
    });
  }

  if (scannerForm) {
    scannerForm.addEventListener("submit", function (e) {
      e.preventDefault();
      const val = (scannerCodeInput && scannerCodeInput.value.trim()) || "";
      if (scannerModal) scannerModal.hidden = true;
      triggerSearch(val);
    });
  }

  // Delegated clicks for date pills, mobile scan button, quick-filter cards, and review modal closing
  document.addEventListener("click", function (e) {
    const mobileScan = e.target.closest(".bottom-nav__scan");
    if (mobileScan) {
      e.preventDefault();
      openScannerModal();
      return;
    }

    const datePill = e.target.closest(".date-pill");
    if (datePill) {
      selectDatePill(datePill);
      return;
    }

    const quickBtn = e.target.closest("[data-quick-search]");
    if (quickBtn) {
      triggerSearch(quickBtn.getAttribute("data-quick-search") || "");
      return;
    }

    if (e.target.hasAttribute("data-close-modal") || e.target === document.getElementById("activity-review-modal")) {
      if (modalRoot) modalRoot.innerHTML = "";
    }
  });

  // Sync hidden date input after week swap
  document.body.addEventListener("htmx:afterSwap", function (e) {
    if (e.detail && e.detail.target && e.detail.target.id === "activity-date-and-feed") {
      const selected = e.detail.target.querySelector(".date-pill.is-selected");
      const dateInput = document.getElementById("activity-date-input");
      if (selected && dateInput && selected.dataset.date) {
        dateInput.value = selected.dataset.date;
      }
    }
  });

  // Close review modal after HTMX form submit completes
  document.body.addEventListener("htmx:afterRequest", function (e) {
    if (e.detail && e.detail.elt && e.detail.elt.hasAttribute("data-close-on-submit")) {
      if (modalRoot) modalRoot.innerHTML = "";
    }
  });
})();
