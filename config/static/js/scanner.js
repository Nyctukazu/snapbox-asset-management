(function () {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const overlay = $("#scanner-overlay");
  if (!overlay) return;

  const viewfinder = $("#scanner-viewfinder");
  const video = $("#scanner-camera");
  const status = $("#scanner-camera-status");
  const torchButton = $("#scanner-torch-button");
  const modeSelector = $("#scanner-mode-selector");
  const modeSlider = $("#scanner-mode-slider");
  const modeOptions = $("#scanner-mode-options");
  const currentLabel = $("#scanner-mode-current-label");
  const currentLabelIcon = $("#scanner-mode-current-icon");
  const currentLabelName = $("#scanner-mode-current-name");
  const modeHandle = $("#scanner-mode-handle");
  const modes = Array.from(modeOptions.querySelectorAll("[data-mode-option]"));

  let scannerOpener = null;
  let previousOverflow = "";
  let closeTimer = null;
  let statusTimer = null;
  let modeTimer = null;
  let modeFadeTimer = null;
  let labelTimer = null;
  let cameraRequestId = 0;
  let cameraStream = null;
  let torchEnabled = false;
  let activeModeIndex = 0;
  let draggingMode = false;

  function setStatus(message, isError) {
    if (!status) return;
    status.textContent = message;
    status.hidden = !message;
    status.setAttribute("role", isError ? "alert" : "status");
  }

  function clearStatus() {
    window.clearTimeout(statusTimer);
    setStatus("", false);
  }

  function showTemporaryStatus(message) {
    clearStatus();
    setStatus(message, true);
    statusTimer = window.setTimeout(clearStatus, 3200);
  }

  function updateTorchState(enabled) {
    torchEnabled = enabled;
    torchButton.classList.toggle("is-on", enabled);
    torchButton.setAttribute("aria-pressed", String(enabled));
    torchButton.setAttribute("aria-label", enabled ? "Turn flashlight off" : "Turn flashlight on");
    torchButton.title = enabled ? "Turn flashlight off" : "Turn flashlight on";
  }

  function stopTracks(stream) {
    if (!stream) return;
    stream.getTracks().forEach((track) => track.stop());
  }

  function stopCamera() {
    cameraRequestId += 1;
    window.clearTimeout(statusTimer);
    const stream = cameraStream;
    cameraStream = null;
    stopTracks(stream);
    if (video) video.srcObject = null;
    if (viewfinder) viewfinder.dataset.cameraState = "idle";
    if (torchButton) {
      torchButton.disabled = true;
      updateTorchState(false);
    }
    setStatus("", false);
  }

  function cameraErrorMessage(error) {
    if (error && (error.name === "NotAllowedError" || error.name === "PermissionDeniedError")) {
      return "Camera access was denied. Allow camera access in your browser settings, then try again.";
    }
    if (error && error.name === "NotFoundError") {
      return "No camera was found on this device.";
    }
    if (error && error.name === "NotReadableError") {
      return "The camera is already in use by another app. Close it and try again.";
    }
    if (error && (error.name === "SecurityError" || error.name === "TypeError")) {
      return "Camera access requires HTTPS or localhost.";
    }
    return "Unable to start the camera. Check your camera settings and try again.";
  }

  async function startCamera() {
    const requestId = ++cameraRequestId;
    const mediaDevices = navigator.mediaDevices;
    torchButton.disabled = true;
    updateTorchState(false);
    viewfinder.dataset.cameraState = "requesting";
    setStatus("Requesting camera access...", false);

    if (!mediaDevices || typeof mediaDevices.getUserMedia !== "function") {
      viewfinder.dataset.cameraState = "error";
      setStatus("Camera access requires HTTPS or localhost.", true);
      return;
    }

    let stream = null;
    try {
      stream = await mediaDevices.getUserMedia({
        audio: false,
        video: { facingMode: { ideal: "environment" } },
      });
      if (requestId !== cameraRequestId || overlay.hidden) {
        stopTracks(stream);
        return;
      }

      const track = stream.getVideoTracks()[0];
      if (!track) throw new Error("The camera stream has no video track.");

      cameraStream = stream;
      video.srcObject = stream;
      await video.play();
      if (requestId !== cameraRequestId || overlay.hidden) {
        stopTracks(stream);
        if (cameraStream === stream) cameraStream = null;
        return;
      }

      viewfinder.dataset.cameraState = "live";
      clearStatus();
      torchButton.disabled = false;
      track.addEventListener("ended", function () {
        if (cameraStream !== stream || overlay.hidden) return;
        stopCamera();
        viewfinder.dataset.cameraState = "error";
        setStatus("The camera stopped. Close the scanner and open it again to retry.", true);
      }, { once: true });
    } catch (error) {
      if (stream) stopTracks(stream);
      if (cameraStream === stream) cameraStream = null;
      if (video.srcObject === stream) video.srcObject = null;
      if (requestId !== cameraRequestId || overlay.hidden) return;
      viewfinder.dataset.cameraState = "error";
      setStatus(cameraErrorMessage(error), true);
      console.error("Unable to start the scanner camera.", error);
    }
  }

  async function toggleTorch() {
    const track = cameraStream && cameraStream.getVideoTracks()[0];
    if (!track) {
      showTemporaryStatus("Wait for the camera to start before using the flashlight.");
      return;
    }

    try {
      if (typeof track.getCapabilities !== "function" || !track.getCapabilities().torch) {
        showTemporaryStatus("The flashlight is not available on this camera.");
        return;
      }
      if (typeof track.applyConstraints !== "function") {
        showTemporaryStatus("Flashlight control is not supported on this device.");
        return;
      }

      const nextState = !torchEnabled;
      await track.applyConstraints({ advanced: [{ torch: nextState }] });
      if (cameraStream && cameraStream.getVideoTracks()[0] === track && !overlay.hidden) {
        updateTorchState(nextState);
        clearStatus();
      }
    } catch (error) {
      showTemporaryStatus("Unable to change the flashlight setting on this camera.");
      console.error("Unable to change the scanner flashlight.", error);
    }
  }

  function showCurrentModeLabel() {
    currentLabel.classList.add("is-visible");
    window.clearTimeout(labelTimer);
    labelTimer = window.setTimeout(() => currentLabel.classList.remove("is-visible"), 1500);
  }

  function updateMode(index) {
    activeModeIndex = Math.max(0, Math.min(modes.length - 1, index));
    const selected = modes[activeModeIndex];
    const modeName = selected.querySelector("span").textContent;
    const icon = selected.querySelector("img");

    modeSelector.dataset.mode = selected.dataset.modeOption;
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
      marker.classList.toggle("is-active", marker.dataset.modeMarker === selected.dataset.modeOption);
    });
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
    showModeOptions();
    updateMode(index);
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
    updateMode(0);
    showCurrentModeLabel();
    startCamera();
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
    stopCamera();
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
    if (target.closest("#scanner-torch-button")) {
      toggleTorch();
      return;
    }
    const modeOption = target.closest("[data-mode-option]");
    if (modeOption && modeOptions.contains(modeOption)) {
      selectMode(modes.indexOf(modeOption));
      modeSlider.focus();
    }
  });

  modeSlider.addEventListener("pointerdown", function (event) {
    event.preventDefault();
    draggingMode = true;
    showModeOptions();
    updateMode(indexAtPointer(event.clientY));
    modeSlider.focus();
    modeSlider.setPointerCapture(event.pointerId);
  });

  modeSlider.addEventListener("pointermove", function (event) {
    if (draggingMode) updateMode(indexAtPointer(event.clientY));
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
    event.preventDefault();
    showModeOptions();
    updateMode(activeModeIndex + (event.deltaY > 0 ? 1 : -1));
    scheduleModeOptionsFade();
  }, { passive: false });

  modeSlider.addEventListener("keydown", function (event) {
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
      overlay.querySelectorAll("button:not([disabled]), input:not([disabled]), [role='slider'][tabindex]")
    ).filter((element) => !element.closest("[inert]") && window.getComputedStyle(element).visibility !== "hidden");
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

  window.addEventListener("pagehide", stopCamera);
})();
