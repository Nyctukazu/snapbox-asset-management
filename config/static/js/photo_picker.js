/* SnapBox · Shared Photo Picker & Live Camera Capture Controller */
(function () {
  "use strict";

  const MAX_PHOTO_BYTES = 5 * 1024 * 1024;
  const MAX_CAPTURE_EDGE = 1600;
  const ALLOWED_TYPES = new Set(["image/jpeg", "image/png", "image/webp"]);
  const ALLOWED_EXTENSIONS = /\.(jpe?g|png|webp)$/i;

  const modal = document.getElementById("photo-capture-modal");
  const video = document.getElementById("photo-capture-video");
  const canvas = document.getElementById("photo-capture-canvas");
  const snapshot = document.getElementById("photo-capture-snapshot");
  const errorBox = document.getElementById("photo-capture-error");
  const errorText = document.getElementById("photo-capture-error-text");
  const nativeBtn = document.getElementById("photo-capture-native-btn");
  const nativeInput = document.getElementById("photo-capture-native-input");
  const flipBtn = document.getElementById("photo-capture-flip");
  const shutterBtn = document.getElementById("photo-capture-shutter");
  const retakeBtn = document.getElementById("photo-capture-retake");
  const confirmBtn = document.getElementById("photo-capture-confirm");
  const liveActions = document.getElementById("photo-capture-live-actions");
  const reviewActions = document.getElementById("photo-capture-review-actions");

  let activePicker = null;
  let activeStream = null;
  let activeFacing = "environment";
  let capturedBlob = null;
  let snapshotUrl = null;
  let openerEl = null;

  function setStatus(picker, message) {
    const statusEl = picker && picker.querySelector("[data-photo-status]");
    if (statusEl) statusEl.textContent = message || "";
  }

  function revokePreviewUrl(preview) {
    if (!preview) return;
    if (preview.dataset.objectUrl) {
      URL.revokeObjectURL(preview.dataset.objectUrl);
      delete preview.dataset.objectUrl;
    }
  }

  function applyFileToPicker(picker, file) {
    if (!picker || !file) return false;
    const typeOk = file.type
      ? file.type.startsWith("image/") || ALLOWED_TYPES.has(file.type)
      : ALLOWED_EXTENSIONS.test(file.name || "");
    if (!typeOk) {
      setStatus(picker, "Please choose a JPG, PNG, or WebP image.");
      return false;
    }
    if (file.size > MAX_PHOTO_BYTES) {
      setStatus(picker, "Photo must be 5 MB or smaller.");
      return false;
    }
    setStatus(picker, "");

    const removeInput = picker.querySelector("[data-photo-remove-input]");
    if (removeInput) removeInput.value = "0";

    const preview = picker.querySelector("[data-photo-preview]");
    if (preview) {
      revokePreviewUrl(preview);
      const url = URL.createObjectURL(file);
      preview.dataset.objectUrl = url;
      const img = document.createElement("img");
      img.src = url;
      img.alt = "";
      preview.replaceChildren(img);
    }

    const removeBtn = picker.querySelector("[data-photo-remove-trigger]");
    if (removeBtn) {
      removeBtn.hidden = false;
      removeBtn.disabled = false;
    }
    return true;
  }

  function assignFileToInput(fileInput, file) {
    if (!fileInput || !file) return false;
    if (typeof DataTransfer === "undefined") return false;
    const dt = new DataTransfer();
    dt.items.add(file);
    fileInput.files = dt.files;
    fileInput.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }

  function resetToFallback(picker) {
    if (!picker) return;
    setStatus(picker, "");
    const fileInput = picker.querySelector("[data-photo-input]");
    if (fileInput) fileInput.value = "";
    const removeInput = picker.querySelector("[data-photo-remove-input]");
    if (removeInput) removeInput.value = "1";

    const preview = picker.querySelector("[data-photo-preview]");
    const fallbackTpl = picker.querySelector("template[data-photo-fallback]");
    if (preview && fallbackTpl) {
      revokePreviewUrl(preview);
      preview.replaceChildren(fallbackTpl.content.cloneNode(true));
    }

    const removeBtn = picker.querySelector("[data-photo-remove-trigger]");
    if (removeBtn && removeBtn.hasAttribute("data-hide-when-empty")) {
      removeBtn.hidden = true;
    }
  }

  function stopStream() {
    if (activeStream) {
      activeStream.getTracks().forEach((track) => {
        try {
          track.stop();
        } catch (err) {
          /* ignore */
        }
      });
      activeStream = null;
    }
    if (video) {
      video.srcObject = null;
    }
  }

  function clearSnapshot() {
    capturedBlob = null;
    if (snapshotUrl) {
      URL.revokeObjectURL(snapshotUrl);
      snapshotUrl = null;
    }
    if (snapshot) {
      snapshot.removeAttribute("src");
      snapshot.hidden = true;
    }
  }

  function showError(message) {
    stopStream();
    clearSnapshot();
    if (video) video.hidden = true;
    if (errorText) errorText.textContent = message;
    if (errorBox) errorBox.hidden = false;
    if (nativeInput) nativeInput.setAttribute("capture", activeFacing);
    if (shutterBtn) shutterBtn.disabled = true;
    if (liveActions) liveActions.hidden = false;
    if (reviewActions) reviewActions.hidden = true;
  }

  async function startCamera(facing) {
    if (!modal || !video) return;
    clearSnapshot();
    if (errorBox) errorBox.hidden = true;
    if (reviewActions) reviewActions.hidden = true;
    if (liveActions) liveActions.hidden = false;
    if (shutterBtn) shutterBtn.disabled = true;
    video.hidden = false;

    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
      showError("Live camera preview isn't available in this browser. Use your device camera or choose a file instead.");
      return;
    }

    stopStream();
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: facing } },
        audio: false,
      });
    } catch (firstErr) {
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          video: true,
          audio: false,
        });
      } catch (err) {
        const name = err && err.name;
        if (name === "NotAllowedError" || name === "PermissionDeniedError") {
          showError("Camera permission was denied. Allow camera access or use your device camera / file picker.");
        } else if (name === "NotFoundError" || name === "DevicesNotFoundError") {
          showError("No camera was found on this device. You can choose an image from your files instead.");
        } else {
          showError("Unable to start the camera. Try again or use your device camera / file picker.");
        }
        return;
      }
    }

    if (!modal || modal.hidden) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }

    activeStream = stream;
    video.srcObject = stream;
    try {
      await video.play();
    } catch (playErr) {
      /* autoplay might resolve asynchronously */
    }
    if (video.readyState < 2) {
      await new Promise((resolve) => {
        const done = () => resolve();
        video.addEventListener("loadedmetadata", done, { once: true });
        setTimeout(done, 1500);
      });
    }
    if (shutterBtn) shutterBtn.disabled = false;
  }

  function openModal(picker, facing, triggerEl) {
    if (!modal || !picker) return;
    activePicker = picker;
    activeFacing = facing === "user" ? "user" : "environment";
    openerEl = triggerEl || document.activeElement;
    window.dispatchEvent(new CustomEvent("snapbox:modal:open", { detail: { source: "photo-picker" } }));
    modal.hidden = false;
    document.body.style.overflow = "hidden";
    startCamera(activeFacing);
  }

  function closeModal() {
    if (!modal || modal.hidden) return;
    stopStream();
    clearSnapshot();
    modal.hidden = true;
    document.body.style.overflow = "";
    const focusTarget = openerEl;
    activePicker = null;
    openerEl = null;
    if (focusTarget && typeof focusTarget.focus === "function") {
      try {
        focusTarget.focus();
      } catch (err) {
        /* ignore */
      }
    }
  }

  function captureFrame() {
    if (!video || !canvas || !snapshot || !video.videoWidth || !video.videoHeight) return;
    const srcW = video.videoWidth;
    const srcH = video.videoHeight;
    const scale = Math.min(1, MAX_CAPTURE_EDGE / Math.max(srcW, srcH));
    canvas.width = Math.max(1, Math.round(srcW * scale));
    canvas.height = Math.max(1, Math.round(srcH * scale));
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);

    canvas.toBlob(
      (blob) => {
        if (!blob) return;
        clearSnapshot();
        capturedBlob = blob;
        snapshotUrl = URL.createObjectURL(blob);
        snapshot.src = snapshotUrl;
        snapshot.hidden = false;
        video.hidden = true;
        if (liveActions) liveActions.hidden = true;
        if (reviewActions) reviewActions.hidden = false;
        stopStream();
      },
      "image/jpeg",
      0.9
    );
  }

  // Event delegation for all [data-photo-picker] widgets
  document.addEventListener("click", (event) => {
    const fileBtn = event.target.closest("[data-photo-file-trigger]");
    if (fileBtn) {
      const picker = fileBtn.closest("[data-photo-picker]");
      const input = picker && picker.querySelector("[data-photo-input]");
      if (input) input.click();
      return;
    }

    const cameraBtn = event.target.closest("[data-photo-camera-trigger]");
    if (cameraBtn) {
      event.preventDefault();
      const picker = cameraBtn.closest("[data-photo-picker]");
      if (!picker) return;
      const facing = cameraBtn.getAttribute("data-camera-facing") || "environment";
      if (modal) {
        openModal(picker, facing, cameraBtn);
      } else {
        const input = picker.querySelector("[data-photo-input]");
        if (input) input.click();
      }
      return;
    }

    const removeBtn = event.target.closest("[data-photo-remove-trigger]");
    if (removeBtn) {
      const picker = removeBtn.closest("[data-photo-picker]");
      if (picker) resetToFallback(picker);
      return;
    }

    if (event.target.closest("[data-photo-modal-close]")) {
      closeModal();
    }
  });

  document.addEventListener("change", (event) => {
    const input = event.target.closest("[data-photo-input]");
    if (!input) return;
    const picker = input.closest("[data-photo-picker]");
    if (!picker) return;
    const file = input.files && input.files[0];
    if (!file) return;
    const ok = applyFileToPicker(picker, file);
    if (!ok) {
      input.value = "";
    }
  });

  if (flipBtn) {
    flipBtn.addEventListener("click", () => {
      activeFacing = activeFacing === "user" ? "environment" : "user";
      startCamera(activeFacing);
    });
  }

  if (shutterBtn) {
    shutterBtn.addEventListener("click", captureFrame);
  }

  if (retakeBtn) {
    retakeBtn.addEventListener("click", () => startCamera(activeFacing));
  }

  if (confirmBtn) {
    confirmBtn.addEventListener("click", () => {
      if (!capturedBlob || !activePicker) {
        closeModal();
        return;
      }
      const fileInput = activePicker.querySelector("[data-photo-input]");
      const file = new File([capturedBlob], `snapbox-photo-${Date.now()}.jpg`, {
        type: "image/jpeg",
      });
      if (!assignFileToInput(fileInput, file)) {
        setStatus(activePicker, "Unable to attach captured photo. Please choose a file instead.");
      }
      closeModal();
    });
  }

  if (nativeBtn && nativeInput) {
    nativeBtn.addEventListener("click", () => nativeInput.click());
    nativeInput.addEventListener("change", () => {
      const file = nativeInput.files && nativeInput.files[0];
      if (!file || !activePicker) return;
      const fileInput = activePicker.querySelector("[data-photo-input]");
      if (!assignFileToInput(fileInput, file)) {
        applyFileToPicker(activePicker, file);
      }
      nativeInput.value = "";
      closeModal();
    });
  }

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && modal && !modal.hidden) {
      closeModal();
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden && modal && !modal.hidden) {
      stopStream();
    }
  });

  window.addEventListener("pagehide", stopStream);
})();
