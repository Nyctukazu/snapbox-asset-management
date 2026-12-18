(function () {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const overlay = $("#scanner-overlay");
  if (!overlay) return;

  const modeSelector = $("#scanner-mode-selector");
  const modeSlider = $("#scanner-mode-slider");
  const modeOptions = $("#scanner-mode-options");
  const currentLabel = $("#scanner-mode-current-label");
  const currentLabelIcon = $("#scanner-mode-current-icon");
  const currentLabelName = $("#scanner-mode-current-name");
  const modeHandle = $("#scanner-mode-handle");
  const readonlyBanner = $("#scanner-readonly-banner");
  const workflowToggle = $("#scanner-workflow-toggle");
  const batchSlot = $("#scanner-batch-slot");
  const modes = Array.from(modeOptions.querySelectorAll("[data-mode-option]"));

  function isReadOnly() {
    return overlay.dataset.scannerReadonly === "true" || document.documentElement.dataset.theme === "admin";
  }

  let scannerOpener = null;
  let previousOverflow = "";
  let closeTimer = null;
  let modeTimer = null;
  let modeFadeTimer = null;
  let labelTimer = null;
  let activeModeIndex = 0;
  let draggingMode = false;

  function emit(name, detail) {
    overlay.dispatchEvent(new CustomEvent(name, { bubbles: true, detail: detail || {} }));
  }

  function showCurrentModeLabel() {
    currentLabel.classList.add("is-visible");
    window.clearTimeout(labelTimer);
    labelTimer = window.setTimeout(() => currentLabel.classList.remove("is-visible"), 1500);
  }

  function modeIndexByKey(modeKey) {
    if (!modeKey) return 0;
    const normalized = String(modeKey).trim().toLowerCase().replace("_", "-");
    const mapped = normalized === "audit" ? "verify" : normalized;
    const idx = modes.findIndex((option) => option.dataset.modeOption === mapped);
    return idx >= 0 ? idx : 0;
  }

  function updateMode(index, silent) {
    if (isReadOnly()) index = 0;
    activeModeIndex = Math.max(0, Math.min(modes.length - 1, index));
    const selected = modes[activeModeIndex];
    const modeKey = selected.dataset.modeOption;
    const modeName = selected.querySelector("span").textContent;
    const icon = selected.querySelector("img");

    modeSelector.dataset.mode = modeKey;
    modeHandle.src = selected.dataset.modeHandle;
    modeHandle.style.top = (3 + activeModeIndex * 52.5) + "px";
    currentLabel.style.top = (4 + activeModeIndex * 52.5) + "px";
    currentLabelName.textContent = modeName;
    currentLabelIcon.src = icon.dataset.modeIconDefault;
    modeSlider.setAttribute("aria-valuenow", String(activeModeIndex + 1));
    modeSlider.setAttribute("aria-valuetext", modeName);

    modes.forEach((option, optionIndex) => {
      const isSelected = optionIndex === activeModeIndex;
      const optionIcon = option.querySelector("img");
      option.classList.toggle("is-selected", isSelected);
      option.setAttribute("aria-pressed", String(isSelected));
      optionIcon.src = isSelected
        ? optionIcon.dataset.modeIconSelected
        : optionIcon.dataset.modeIconDefault;
    });

    modeSelector.querySelectorAll("[data-mode-marker]").forEach((marker) => {
      marker.classList.toggle("is-active", marker.dataset.modeMarker === modeKey);
    });

    if (!silent) {
      emit("snapbox:scanner:modechange", { mode: modeKey });
    }
  }

  function showModeOptions() {
    window.clearTimeout(modeTimer);
    window.clearTimeout(modeFadeTimer);
    modeSelector.classList.remove("is-fading");
    modeSelector.classList.add("is-expanded");
    modeOptions.inert = false;
    modeOptions.setAttribute("aria-hidden", "false");
  }

  function scheduleModeOptionsFade() {
    window.clearTimeout(modeTimer);
    window.clearTimeout(modeFadeTimer);
    modeTimer = window.setTimeout(() => {
      modeSelector.classList.add("is-fading");
      modeOptions.inert = true;
      modeOptions.setAttribute("aria-hidden", "true");
      modeFadeTimer = window.setTimeout(() => {
        modeSelector.classList.remove("is-expanded", "is-fading");
        if (modeOptions.contains(document.activeElement)) modeSlider.focus();
        showCurrentModeLabel();
      }, 360);
    }, 950);
  }

  function selectMode(index) {
    if (isReadOnly()) return;
    showModeOptions();
    updateMode(index, false);
    scheduleModeOptionsFade();
  }

  function indexAtPointer(clientY) {
    const bounds = modeSlider.getBoundingClientRect();
    const position = clientY - bounds.top;
    return Math.round((position - 26) / 52.5);
  }

  function openScanner(opener) {
    if (!overlay.hidden) return;
    scannerOpener = opener || document.activeElement;
    previousOverflow = document.body.style.overflow;
    window.clearTimeout(closeTimer);
    overlay.hidden = false;
    overlay.inert = false;
    overlay.setAttribute("aria-hidden", "false");
    document.querySelectorAll("[data-open-scanner]").forEach((trigger) => {
      trigger.setAttribute("aria-expanded", "true");
    });
    document.body.style.overflow = "hidden";
    window.requestAnimationFrame(() => {
      if (!overlay.hidden && !overlay.inert) overlay.classList.add("is-open");
    });
    const closeButton = $(".scanner-sheet__handle", overlay);
    if (closeButton) closeButton.focus();

    const readOnly = Boolean(
      (opener && opener.dataset && opener.dataset.scannerReadonly === "true") ||
      document.documentElement.dataset.theme === "admin"
    );
    overlay.dataset.scannerReadonly = readOnly ? "true" : "false";
    overlay.classList.toggle("is-readonly", readOnly);
    if (readonlyBanner) readonlyBanner.hidden = !readOnly;
    if (workflowToggle) workflowToggle.hidden = readOnly;
    if (batchSlot) batchSlot.hidden = readOnly;
    if (modeSelector) {
      modeSelector.hidden = readOnly;
      modeSelector.inert = readOnly;
    }

    const requestedMode = readOnly
      ? "view"
      : opener && opener.dataset
        ? opener.dataset.scannerMode
        : null;
    const requestedWorkflow = readOnly
      ? "single"
      : opener && opener.dataset
        ? opener.dataset.scannerWorkflow
        : null;
    updateMode(modeIndexByKey(requestedMode), true);
    showCurrentModeLabel();

    emit("snapbox:scanner:open", {
      mode: modeSelector.dataset.mode,
      workflow: requestedWorkflow || overlay.dataset.scanWorkflow || "single",
      readOnly,
      opener: opener || null,
    });
  }

  function closeScanner() {
    if (overlay.hidden) return;
    overlay.classList.remove("is-open");
    overlay.inert = true;
    overlay.setAttribute("aria-hidden", "true");
    document.querySelectorAll("[data-open-scanner]").forEach((trigger) => {
      trigger.setAttribute("aria-expanded", "false");
    });
    document.body.style.overflow = previousOverflow;
    if (scannerOpener && typeof scannerOpener.focus === "function") scannerOpener.focus();
    scannerOpener = null;

    emit("snapbox:scanner:close", {});

    window.clearTimeout(modeTimer);
    window.clearTimeout(modeFadeTimer);
    window.clearTimeout(labelTimer);
    modeOptions.inert = true;
    modeOptions.setAttribute("aria-hidden", "true");
    modeSelector.classList.remove("is-expanded", "is-fading");
    currentLabel.classList.remove("is-visible");
    closeTimer = window.setTimeout(() => {
      overlay.hidden = true;
    }, 300);
  }

  overlay.addEventListener("snapbox:scanner:set-mode", function (event) {
    if (isReadOnly()) return;
    const modeKey = event.detail && event.detail.mode;
    if (!modeKey) return;
    updateMode(modeIndexByKey(modeKey), false);
    showCurrentModeLabel();
  });

  document.addEventListener("click", function (event) {
    const target = event.target;
    const opener = target.closest("[data-open-scanner]");
    if (opener) {
      event.preventDefault();
      openScanner(opener);
      return;
    }
    if (target.closest("[data-close-scanner]")) {
      closeScanner();
      return;
    }
    const modeOption = target.closest("[data-mode-option]");
    if (modeOption && modeOptions.contains(modeOption) && !isReadOnly()) {
      selectMode(modes.indexOf(modeOption));
      modeSlider.focus();
    }
  });

  modeSlider.addEventListener("pointerdown", function (event) {
    if (isReadOnly()) return;
    event.preventDefault();
    draggingMode = true;
    showModeOptions();
    updateMode(indexAtPointer(event.clientY), false);
    modeSlider.focus();
    modeSlider.setPointerCapture(event.pointerId);
  });

  modeSlider.addEventListener("pointermove", function (event) {
    if (draggingMode) updateMode(indexAtPointer(event.clientY), false);
  });

  modeSlider.addEventListener("pointerup", function () {
    if (!draggingMode) return;
    draggingMode = false;
    scheduleModeOptionsFade();
  });

  modeSlider.addEventListener("pointercancel", function () {
    if (!draggingMode) return;
    draggingMode = false;
    scheduleModeOptionsFade();
  });

  modeSlider.addEventListener("wheel", function (event) {
    if (isReadOnly()) return;
    event.preventDefault();
    showModeOptions();
    updateMode(activeModeIndex + (event.deltaY > 0 ? 1 : -1), false);
    scheduleModeOptionsFade();
  }, { passive: false });

  modeSlider.addEventListener("keydown", function (event) {
    if (isReadOnly()) return;
    let nextIndex = activeModeIndex;
    if (event.key === "ArrowDown" || event.key === "ArrowRight" || event.key === "PageDown") {
      nextIndex += 1;
    } else if (event.key === "ArrowUp" || event.key === "ArrowLeft" || event.key === "PageUp") {
      nextIndex -= 1;
    } else if (event.key === "Home") {
      nextIndex = 0;
    } else if (event.key === "End") {
      nextIndex = modes.length - 1;
    } else {
      return;
    }
    event.preventDefault();
    selectMode(nextIndex);
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      closeScanner();
      return;
    }
    if (event.key !== "Tab" || overlay.hidden || overlay.inert) return;

    const focusable = Array.from(
      overlay.querySelectorAll(
        "a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [role='slider'][tabindex]"
      )
    ).filter(
      (element) =>
        !element.hidden &&
        !element.closest("[hidden]") &&
        !element.closest("[inert]") &&
        window.getComputedStyle(element).visibility !== "hidden"
    );
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && (document.activeElement === first || !overlay.contains(document.activeElement))) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && (document.activeElement === last || !overlay.contains(document.activeElement))) {
      event.preventDefault();
      first.focus();
    }
  });
})();
