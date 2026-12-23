(function () {
  "use strict";

  if (typeof window.__snapboxActivityInit === "function") {
    window.__snapboxActivityInit();
    return;
  }

  const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const MONTHS_LONG = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
  ];
  const MONTHS_SHORT = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
  ];

  const reducedMotionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");

  const getSearchInput = () => document.getElementById("activity-search-input");
  const getModalRoot = () => document.getElementById("activity-modal-root");
  const getScannerModal = () => document.getElementById("scanner-modal");
  const searchInput = getSearchInput();
  const scannerBtn = document.getElementById("scanner-fab-btn");
  const scannerModal = getScannerModal();
  const scannerForm = document.getElementById("scanner-lookup-form");
  const scannerCodeInput = document.getElementById("scanner-code-input");

  let activeWheelCleanup = null;

  /* ---------- Local calendar date helpers (never use UTC Date("YYYY-MM-DD")) ---------- */
  function parseIsoDate(iso) {
    const parts = (iso || "").split("-");
    if (parts.length !== 3) return new Date();
    const year = Number(parts[0]);
    const month = Number(parts[1]) - 1;
    const day = Number(parts[2]);
    return new Date(year, month, day);
  }

  function toIsoDate(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function addDays(d, delta) {
    return new Date(d.getFullYear(), d.getMonth(), d.getDate() + delta);
  }

  function formatDateLabel(d, todayIso) {
    const iso = toIsoDate(d);
    const mon = MONTHS_SHORT[d.getMonth()];
    if (iso === todayIso) {
      return `Today · ${mon} ${d.getDate()}, ${d.getFullYear()}`;
    }
    const dow = WEEKDAYS[d.getDay()];
    return `${dow}, ${mon} ${d.getDate()}, ${d.getFullYear()}`;
  }

  function createDatePillElement(dateObj, todayIso) {
    const iso = toIsoDate(dateObj);
    const monthName = MONTHS_LONG[dateObj.getMonth()];
    const yearNum = String(dateObj.getFullYear());
    const weekday = WEEKDAYS[dateObj.getDay()];
    const dayNum = String(dateObj.getDate());
    const fullLabel = formatDateLabel(dateObj, todayIso);
    const isToday = iso === todayIso;

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = isToday ? "date-pill is-today" : "date-pill";
    btn.setAttribute("role", "radio");
    btn.setAttribute("aria-checked", "false");
    btn.setAttribute("aria-label", fullLabel);
    btn.dataset.date = iso;
    btn.dataset.dateLabel = fullLabel;
    btn.dataset.month = monthName;
    btn.dataset.year = yearNum;
    btn.dataset.distance = "3";

    const dowSpan = document.createElement("span");
    dowSpan.className = "date-pill__dow";
    dowSpan.textContent = weekday;

    const numSpan = document.createElement("span");
    numSpan.className = "date-pill__num";
    numSpan.textContent = dayNum;

    btn.appendChild(dowSpan);
    btn.appendChild(numSpan);

    return btn;
  }

  /* ---------- Search & Scanner helpers ---------- */
  function triggerSearch(value) {
    if (!searchInput) return;
    searchInput.value = value;
    searchInput.focus();
    searchInput.dispatchEvent(new Event("search", { bubbles: true }));
  }

  function openScannerModal() {
    if (!scannerModal) return;
    scannerModal.hidden = false;
    if (scannerCodeInput) {
      scannerCodeInput.focus();
      scannerCodeInput.select();
    }
  }

  /* ---------- Centered Scroll Wheel Date Picker ---------- */
  function getPillCenterScrollLeft(strip, pill) {
    return pill.offsetLeft + pill.offsetWidth / 2 - strip.clientWidth / 2;
  }

  function findCenteredPill(strip) {
    const pills = strip.querySelectorAll(".date-pill");
    if (!pills.length) return null;
    const viewportCenter = strip.scrollLeft + strip.clientWidth / 2;
    let best = pills[0];
    let bestDist = Infinity;
    for (let i = 0; i < pills.length; i += 1) {
      const p = pills[i];
      const pillCenter = p.offsetLeft + p.offsetWidth / 2;
      const dist = Math.abs(pillCenter - viewportCenter);
      if (dist < bestDist) {
        bestDist = dist;
        best = p;
      }
    }
    return best;
  }

  function scrollToPill(strip, pill, smooth) {
    if (!strip || !pill) return;
    const targetLeft = getPillCenterScrollLeft(strip, pill);
    const useSmooth = smooth && !reducedMotionQuery.matches;
    strip.scrollTo({
      left: targetLeft,
      behavior: useSmooth ? "smooth" : "auto",
    });
  }

  function buildActivityUrl(picker, isoDate) {
    const base = picker.dataset.activityUrl || window.location.pathname;
    const url = new URL(base, window.location.origin);
    url.searchParams.set("date", isoDate);

    const qVal = searchInput ? searchInput.value.trim() : "";
    if (qVal) {
      url.searchParams.set("q", qVal);
    }

    const filterInput = document.querySelector(".nav-search input[name='filter']");
    const feedEl = document.getElementById("activity-feed");
    const filterMode =
      (filterInput && filterInput.value) ||
      (feedEl && feedEl.dataset.filterMode) ||
      "";
    if (filterMode === "critical" || filterMode === "assets" || filterMode === "accounts") {
      url.searchParams.set("filter", filterMode);
    }

    return url.pathname + url.search;
  }

  function syncExportLink(isoDate) {
    const exportBtn = document.getElementById("activity-export-btn");
    if (!exportBtn) return;
    const base = exportBtn.dataset.exportBase || window.location.pathname;
    const url = new URL(base, window.location.origin);

    const picker = document.getElementById("activity-date-picker");
    const feedEl = document.getElementById("activity-feed");
    const dateVal =
      isoDate ||
      (feedEl && feedEl.dataset.selectedDate) ||
      (picker && picker.dataset.selectedDate) ||
      "";
    if (dateVal) url.searchParams.set("date", dateVal);
    url.searchParams.set("export", "csv");

    const qVal = searchInput ? searchInput.value.trim() : "";
    if (qVal) url.searchParams.set("q", qVal);

    const filterInput = document.querySelector(".nav-search input[name='filter']");
    const filterMode =
      (feedEl && feedEl.dataset.filterMode) ||
      (filterInput && filterInput.value) ||
      "";
    if (filterMode === "critical" || filterMode === "assets" || filterMode === "accounts") {
      url.searchParams.set("filter", filterMode);
    }

    exportBtn.setAttribute("href", url.pathname + url.search);
  }

  function initDateWheel() {
    if (activeWheelCleanup) {
      activeWheelCleanup();
      activeWheelCleanup = null;
    }

    const picker = document.getElementById("activity-date-picker");
    const strip = document.getElementById("activity-date-strip");
    if (!picker || !strip) return;

    const monthEl = document.getElementById("date-picker-month");
    const yearEl = document.getElementById("date-picker-year");
    const pickedBadge = document.getElementById("selected-date-pill");
    const todayBtn = picker.querySelector("[data-jump-today]");
    const calendarBtn = document.getElementById("date-picker-calendar-btn");
    const calendarInput = document.getElementById("date-picker-calendar-input");
    const todayIso = picker.dataset.today || toIsoDate(new Date());

    let lastLoadedDate = picker.dataset.selectedDate || "";
    let isDragging = false;
    let suppressNextClick = false;
    let dragStartX = 0;
    let dragStartScrollLeft = 0;
    let rafId = 0;
    let settleTimer = 0;
    let resizeTimer = 0;
    let badgeTimer = 0;

    function reindexPills() {
      const pills = strip.querySelectorAll(".date-pill");
      for (let i = 0; i < pills.length; i += 1) {
        pills[i].dataset.index = String(i);
      }
      return pills;
    }

    function maybeExtendEdges(centeredPill) {
      const pills = strip.querySelectorAll(".date-pill");
      if (!pills.length || !centeredPill) return;
      const idx = Number(centeredPill.dataset.index);

      if (idx < 7) {
        const firstDate = parseIsoDate(pills[0].dataset.date);
        const oldWidth = strip.scrollWidth;
        const prevSnap = strip.style.scrollSnapType;
        strip.style.scrollSnapType = "none";

        const frag = document.createDocumentFragment();
        for (let offset = -14; offset <= -1; offset += 1) {
          frag.appendChild(createDatePillElement(addDays(firstDate, offset), todayIso));
        }
        strip.prepend(frag);

        const newWidth = strip.scrollWidth;
        strip.scrollLeft += newWidth - oldWidth;
        void strip.offsetWidth;
        strip.style.scrollSnapType = prevSnap;
        reindexPills();
      } else if (idx > pills.length - 8) {
        const lastDate = parseIsoDate(pills[pills.length - 1].dataset.date);
        const frag = document.createDocumentFragment();
        for (let offset = 1; offset <= 14; offset += 1) {
          frag.appendChild(createDatePillElement(addDays(lastDate, offset), todayIso));
        }
        strip.append(frag);
        reindexPills();
      }
    }

    function updateVisualState(centeredPill) {
      if (!centeredPill) return;
      const pills = strip.querySelectorAll(".date-pill");
      const pickedIdx = Number(centeredPill.dataset.index);

      for (let i = 0; i < pills.length; i += 1) {
        const p = pills[i];
        const dist = Math.min(Math.abs(i - pickedIdx), 3);
        p.dataset.distance = String(dist);
        p.classList.toggle("is-selected", dist === 0);
        p.setAttribute("aria-checked", dist === 0 ? "true" : "false");
      }

      if (monthEl && centeredPill.dataset.month) {
        monthEl.textContent = centeredPill.dataset.month;
      }
      if (yearEl && centeredPill.dataset.year) {
        yearEl.textContent = centeredPill.dataset.year;
      }
      if (pickedBadge && centeredPill.dataset.dateLabel && pickedBadge.textContent !== centeredPill.dataset.dateLabel) {
        pickedBadge.textContent = centeredPill.dataset.dateLabel;
      }
      if (todayBtn && centeredPill.dataset.date) {
        todayBtn.hidden = centeredPill.dataset.date === todayIso;
      }
      if (calendarInput && centeredPill.dataset.date && calendarInput.value !== centeredPill.dataset.date) {
        calendarInput.value = centeredPill.dataset.date;
      }
    }

    function commitCenteredDate() {
      if (isDragging) return;
      const centered = findCenteredPill(strip);
      if (!centered) return;

      maybeExtendEdges(centered);
      updateVisualState(centered);

      const nextDate = centered.dataset.date;
      if (!nextDate || nextDate === lastLoadedDate) return;

      lastLoadedDate = nextDate;
      picker.dataset.selectedDate = nextDate;

      const dateInput = document.getElementById("activity-date-input");
      if (dateInput) dateInput.value = nextDate;
      if (calendarInput) calendarInput.value = nextDate;
      syncExportLink(nextDate);

      if (pickedBadge) {
        pickedBadge.classList.remove("is-updating");
        void pickedBadge.offsetWidth;
        pickedBadge.classList.add("is-updating");
        clearTimeout(badgeTimer);
        badgeTimer = setTimeout(function () {
          pickedBadge.classList.remove("is-updating");
        }, 240);
      }

      const nextUrl = buildActivityUrl(picker, nextDate);
      window.history.replaceState({}, "", nextUrl);

      const feed = document.getElementById("activity-feed");
      if (window.htmx && feed) {
        feed.classList.add("is-loading");
        window.htmx.ajax("GET", nextUrl, {
          target: "#activity-feed",
          swap: "outerHTML",
        });
      } else {
        window.location.href = nextUrl;
      }
    }

    function scheduleSettle() {
      clearTimeout(settleTimer);
      settleTimer = setTimeout(commitCenteredDate, 140);
    }

    function onScroll() {
      if (!rafId) {
        rafId = window.requestAnimationFrame(function () {
          rafId = 0;
          const centered = findCenteredPill(strip);
          if (centered) {
            maybeExtendEdges(centered);
            updateVisualState(centered);
          }
        });
      }
      scheduleSettle();
    }

    function onScrollEnd() {
      clearTimeout(settleTimer);
      commitCenteredDate();
    }

    function onWheel(e) {
      if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
        e.preventDefault();
        strip.scrollLeft += e.deltaY;
      }
    }

    function onPointerDown(e) {
      if (e.pointerType !== "mouse" || e.button !== 0) return;
      isDragging = true;
      suppressNextClick = false;
      dragStartX = e.clientX;
      dragStartScrollLeft = strip.scrollLeft;
      strip.classList.add("is-dragging");
      clearTimeout(settleTimer);
    }

    function onPointerMove(e) {
      if (!isDragging) return;
      const dx = e.clientX - dragStartX;
      if (Math.abs(dx) > 5) {
        suppressNextClick = true;
      }
      strip.scrollLeft = dragStartScrollLeft - dx;
    }

    function endDrag() {
      if (!isDragging) return;
      isDragging = false;
      strip.classList.remove("is-dragging");
      const centered = findCenteredPill(strip);
      if (centered) {
        scrollToPill(strip, centered, true);
      }
      scheduleSettle();
      setTimeout(function () {
        suppressNextClick = false;
      }, 60);
    }

    function onStripClick(e) {
      const pill = e.target.closest(".date-pill");
      if (!pill) return;
      if (suppressNextClick) {
        e.preventDefault();
        return;
      }
      scrollToPill(strip, pill, true);
    }

    function onTodayClick(e) {
      const todayPill = strip.querySelector(`.date-pill[data-date="${todayIso}"]`);
      if (todayPill) {
        e.preventDefault();
        e.stopImmediatePropagation();
        scrollToPill(strip, todayPill, true);
      }
    }

    function onCalendarBtnClick() {
      if (!calendarInput) return;
      if (typeof calendarInput.showPicker === "function") {
        try {
          calendarInput.showPicker();
          return;
        } catch (_) {
          // Fall back to focus/click below
        }
      }
      calendarInput.focus();
      calendarInput.click();
    }

    function onCalendarChange() {
      if (!calendarInput || !calendarInput.value) return;
      const chosenIso = calendarInput.value;
      const match = strip.querySelector(`.date-pill[data-date="${chosenIso}"]`);
      if (match) {
        scrollToPill(strip, match, true);
        return;
      }
      const nextUrl = buildActivityUrl(picker, chosenIso);
      const swapUrl = nextUrl + (nextUrl.includes("?") ? "&" : "?") + "swap_week=1";
      window.history.pushState({}, "", nextUrl);
      syncExportLink(chosenIso);
      if (window.htmx) {
        window.htmx.ajax("GET", swapUrl, {
          target: "#activity-date-and-feed",
          swap: "innerHTML",
        });
      } else {
        window.location.href = nextUrl;
      }
    }

    function onKeyDown(e) {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      const current =
        (document.activeElement && document.activeElement.closest(".date-pill")) ||
        findCenteredPill(strip);
      if (!current) return;
      const pills = Array.from(strip.querySelectorAll(".date-pill"));
      const idx = pills.indexOf(current);
      const nextIdx = e.key === "ArrowLeft" ? idx - 1 : idx + 1;
      if (nextIdx >= 0 && nextIdx < pills.length) {
        e.preventDefault();
        const targetPill = pills[nextIdx];
        targetPill.focus({ preventScroll: true });
        scrollToPill(strip, targetPill, true);
      }
    }

    function onResize() {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(function () {
        const selected = strip.querySelector(".date-pill.is-selected") || findCenteredPill(strip);
        if (selected) scrollToPill(strip, selected, false);
      }, 100);
    }

    strip.addEventListener("scroll", onScroll, { passive: true });
    strip.addEventListener("scrollend", onScrollEnd);
    strip.addEventListener("wheel", onWheel, { passive: false });
    strip.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", endDrag);
    window.addEventListener("pointercancel", endDrag);
    strip.addEventListener("click", onStripClick);
    strip.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", onResize);
    if (todayBtn) {
      todayBtn.addEventListener("click", onTodayClick, true);
    }
    if (calendarBtn) {
      calendarBtn.addEventListener("click", onCalendarBtnClick);
    }
    if (calendarInput) {
      calendarInput.addEventListener("change", onCalendarChange);
    }

    // Center the initially selected pill immediately without animation
    const initialPill =
      strip.querySelector(".date-pill.is-selected") ||
      strip.querySelector('.date-pill[data-distance="0"]') ||
      strip.querySelector(".date-pill");
    if (initialPill) {
      scrollToPill(strip, initialPill, false);
      updateVisualState(initialPill);
    }

    activeWheelCleanup = function () {
      cancelAnimationFrame(rafId);
      clearTimeout(settleTimer);
      clearTimeout(resizeTimer);
      clearTimeout(badgeTimer);
      strip.removeEventListener("scroll", onScroll);
      strip.removeEventListener("scrollend", onScrollEnd);
      strip.removeEventListener("wheel", onWheel);
      strip.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", endDrag);
      window.removeEventListener("pointercancel", endDrag);
      strip.removeEventListener("click", onStripClick);
      strip.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", onResize);
      if (todayBtn) {
        todayBtn.removeEventListener("click", onTodayClick, true);
      }
      if (calendarBtn) {
        calendarBtn.removeEventListener("click", onCalendarBtnClick);
      }
      if (calendarInput) {
        calendarInput.removeEventListener("change", onCalendarChange);
      }
    };
  }

  /* ---------- Scanner modal & global Activity handlers ---------- */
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

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") {
      const currentModalRoot = getModalRoot();
      const currentScannerModal = getScannerModal();
      if (currentModalRoot) currentModalRoot.innerHTML = "";
      if (currentScannerModal) currentScannerModal.hidden = true;
    }
  });

  document.addEventListener("click", function (e) {
    const mobileScan = e.target.closest(".bottom-nav__scan");
    if (mobileScan) {
      e.preventDefault();
      openScannerModal();
      return;
    }

    const quickBtn = e.target.closest("[data-quick-search]");
    if (quickBtn) {
      triggerSearch(quickBtn.getAttribute("data-quick-search") || "");
      return;
    }

    if (
      e.target.hasAttribute("data-close-modal") ||
      e.target === document.getElementById("activity-review-modal")
    ) {
      const currentModalRoot = getModalRoot();
      if (currentModalRoot) currentModalRoot.innerHTML = "";
    }
  });

  /* ---------- HTMX lifecycle sync ---------- */
  document.body.addEventListener("htmx:afterSwap", function (e) {
    const target = e.detail && e.detail.target;
    if (!target) return;

    if (target.id === "activity-date-and-feed" || target.id === "sb-page-content") {
      if (document.getElementById("activity-date-and-feed")) {
        initDateWheel();
      }
    }

    const feed = document.getElementById("activity-feed");
    if (feed) {
      feed.classList.remove("is-loading");
      const filterInput = document.querySelector(".nav-search input[name='filter']");
      if (filterInput && feed.dataset.filterMode) {
        filterInput.value = feed.dataset.filterMode;
      }
      const dateInput = document.getElementById("activity-date-input");
      if (dateInput && feed.dataset.selectedDate) {
        dateInput.value = feed.dataset.selectedDate;
      }
      syncExportLink(feed.dataset.selectedDate);
    }
  });

  document.body.addEventListener("htmx:afterRequest", function (e) {
    if (e.detail && e.detail.elt && e.detail.elt.hasAttribute("data-close-on-submit")) {
      const currentModalRoot = getModalRoot();
      if (currentModalRoot) currentModalRoot.innerHTML = "";
    }
  });

  window.addEventListener("snapbox:fragment-mounted", function () {
    if (document.getElementById("activity-date-and-feed")) {
      initDateWheel();
    }
  });

  window.__snapboxActivityInit = function () {
    if (document.getElementById("activity-date-and-feed")) {
      initDateWheel();
    }
  };

  initDateWheel();
})();
