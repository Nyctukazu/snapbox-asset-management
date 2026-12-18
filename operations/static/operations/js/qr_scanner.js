/**
 * Operations QR Scanner Module (@zxing/browser)
 *
 * Isolates camera lifecycle, QR decoding, desktop device switching, debounce,
 * and HTMX/Fetch submission with Idempotency-Key headers inside `operations`.
 * Contains zero domain business logic (HMAC verification, permissions, OCC,
 * and custody transitions are enforced server-side).
 */
(function () {
  "use strict";

  const overlay = document.getElementById("scanner-overlay");
  if (!overlay) return;

  const viewfinder = document.getElementById("scanner-viewfinder");
  const video = document.getElementById("scanner-camera");
  const statusEl = document.getElementById("scanner-camera-status");
  const torchBtn = document.getElementById("scanner-torch-button");
  const modeSelector = document.getElementById("scanner-mode-selector");
  const workflowToggle = document.getElementById("scanner-workflow-toggle");
  const cameraSelectWrap = document.getElementById("scanner-camera-select-wrap");
  const cameraSelect = document.getElementById("scanner-camera-select");
  const pauseBtn = document.getElementById("scanner-pause-button");
  const retryBtn = document.getElementById("scanner-retry-button");
  const resultSlot = document.getElementById("scanner-result-slot");
  const batchSlot = document.getElementById("scanner-batch-slot");
  const lookupForm = document.getElementById("scanner-lookup-form");
  const assetIdInput = document.getElementById("scanner-asset-id");

  const RESOLVE_URL = overlay.dataset.resolveUrl || "/operations/scanner/resolve/";
  const ACTION_URL = overlay.dataset.actionUrl || "/operations/scanner/action/";
  const BATCH_URL = overlay.dataset.batchUrl || "/operations/scanner/batch/";
  const HOLDERS_URL = overlay.dataset.holdersUrl || "/operations/scanner/holders/";
  const ZXING_SRC = overlay.dataset.zxingSrc || "";

  const BATCH_DEBOUNCE_MS = 3000;
  const DECODE_HINT_COOLDOWN_MS = 2500;
  const BATCH_MODES = new Set(["check-in", "check-out", "verify"]);

  let zxingLoadPromise = null;
  let codeReader = null;
  let activeControls = null;
  let sessionGen = 0;
  let isOpen = false;
  let isPaused = false;
  let pausedForSingleReview = false;
  let torchEnabled = false;
  let selectedDeviceId = "";
  let workflow = overlay.dataset.scanWorkflow === "batch" ? "batch" : "single";
  let lastDecodedPayload = "";
  let inFlightScan = false;
  let lastDecodeHintAt = 0;
  let statusTimer = null;
  let holdersLoaded = false;
  let holdersCache = [];

  // Map<unitNumber, { raw_payload, unit_number, name, version, status_display, conflictMessage? }>
  const batchQueue = new Map();
  // Map<rawPayload, timestampMs>
  const recentScans = new Map();
  let pendingBatchIdemKey = null;

  /* ---------- Utilities ---------- */

  function generateUuid() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    const bytes = new Uint8Array(16);
    if (window.crypto && typeof window.crypto.getRandomValues === "function") {
      window.crypto.getRandomValues(bytes);
    } else {
      for (let i = 0; i < 16; i += 1) bytes[i] = Math.floor(Math.random() * 256);
    }
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0"));
    return (
      hex.slice(0, 4).join("") + "-" +
      hex.slice(4, 6).join("") + "-" +
      hex.slice(6, 8).join("") + "-" +
      hex.slice(8, 10).join("") + "-" +
      hex.slice(10, 16).join("")
    );
  }

  function getCsrfToken() {
    const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (match) return decodeURIComponent(match[1]);
    const hxHeaders = document.body && document.body.getAttribute("hx-headers");
    if (hxHeaders) {
      try {
        const parsed = JSON.parse(hxHeaders);
        if (parsed["X-CSRFToken"]) return parsed["X-CSRFToken"];
      } catch (_) {
        // Ignore invalid attribute JSON
      }
    }
    return "";
  }

  function currentMode() {
    return (modeSelector && modeSelector.dataset.mode) || "view";
  }

  function setStatus(message, level, autoClearMs) {
    if (!statusEl) return;
    window.clearTimeout(statusTimer);
    const normalizedLevel = level || "info";
    if (!message) {
      statusEl.textContent = "";
      statusEl.hidden = true;
      statusEl.dataset.statusLevel = "info";
      statusEl.setAttribute("role", "status");
      return;
    }
    const prefixMap = {
      error: "Error: ",
      warning: "Notice: ",
      success: "Done: ",
      info: "",
    };
    const prefix = prefixMap[normalizedLevel] || "";
    statusEl.textContent = message.startsWith(prefix) ? message : prefix + message;
    statusEl.dataset.statusLevel = normalizedLevel;
    statusEl.setAttribute("role", normalizedLevel === "error" ? "alert" : "status");
    statusEl.hidden = false;
    if (autoClearMs) {
      statusTimer = window.setTimeout(() => setStatus("", "info"), autoClearMs);
    }
  }

  function updateTorchUi(enabled) {
    torchEnabled = Boolean(enabled);
    if (!torchBtn) return;
    torchBtn.classList.toggle("is-on", torchEnabled);
    torchBtn.setAttribute("aria-pressed", String(torchEnabled));
    const label = torchEnabled ? "Turn flashlight off" : "Turn flashlight on";
    torchBtn.setAttribute("aria-label", label);
    torchBtn.title = label;
  }

  function updatePauseUi() {
    if (!pauseBtn) return;
    pauseBtn.setAttribute("aria-pressed", String(isPaused));
    pauseBtn.textContent = isPaused ? "Resume scan" : "Pause scan";
  }

  function showRetryButton(visible) {
    if (retryBtn) retryBtn.hidden = !visible;
  }

  function getActiveVideoTrack() {
    const stream = video && video.srcObject;
    if (!stream || typeof stream.getVideoTracks !== "function") return null;
    return stream.getVideoTracks()[0] || null;
  }

  function stopVideoTracks() {
    const stream = video && video.srcObject;
    if (stream && typeof stream.getTracks === "function") {
      stream.getTracks().forEach((track) => {
        try {
          track.stop();
        } catch (_) {
          // Best-effort track teardown
        }
      });
    }
    if (video) {
      try {
        video.pause();
      } catch (_) {
        // Ignore pause errors on unattached elements
      }
      video.srcObject = null;
    }
  }

  /* ---------- @zxing/browser Loader & Lifecycle ---------- */

  function loadZxingBrowser() {
    if (window.ZXingBrowser && window.ZXingBrowser.BrowserQRCodeReader) {
      return Promise.resolve(window.ZXingBrowser);
    }
    if (zxingLoadPromise) return zxingLoadPromise;
    if (!ZXING_SRC) {
      return Promise.reject(new Error("ZXING_BUNDLE_UNCONFIGURED"));
    }
    zxingLoadPromise = new Promise((resolve, reject) => {
      const existing = document.querySelector('script[data-zxing-bundle="true"]');
      if (existing) {
        existing.addEventListener("load", () => {
          if (window.ZXingBrowser && window.ZXingBrowser.BrowserQRCodeReader) {
            resolve(window.ZXingBrowser);
          } else {
            reject(new Error("ZXING_GLOBAL_MISSING"));
          }
        }, { once: true });
        existing.addEventListener("error", () => reject(new Error("ZXING_LOAD_FAILED")), { once: true });
        return;
      }
      const script = document.createElement("script");
      script.src = ZXING_SRC;
      script.async = true;
      script.dataset.zxingBundle = "true";
      script.addEventListener("load", () => {
        if (window.ZXingBrowser && window.ZXingBrowser.BrowserQRCodeReader) {
          resolve(window.ZXingBrowser);
        } else {
          zxingLoadPromise = null;
          reject(new Error("ZXING_GLOBAL_MISSING"));
        }
      }, { once: true });
      script.addEventListener("error", () => {
        zxingLoadPromise = null;
        reject(new Error("ZXING_LOAD_FAILED"));
      }, { once: true });
      document.head.appendChild(script);
    });
    return zxingLoadPromise;
  }

  function teardownCamera() {
    sessionGen += 1;
    window.clearTimeout(statusTimer);
    const controls = activeControls;
    activeControls = null;
    if (controls && typeof controls.stop === "function") {
      try {
        controls.stop();
      } catch (_) {
        // Ignore errors during stop
      }
    }
    if (codeReader && typeof codeReader.reset === "function") {
      try {
        codeReader.reset();
      } catch (_) {
        // Ignore legacy reset errors
      }
    }
    if (window.ZXingBrowser && window.ZXingBrowser.BrowserCodeReader) {
      try {
        if (typeof window.ZXingBrowser.BrowserCodeReader.cleanVideoSource === "function" && video) {
          window.ZXingBrowser.BrowserCodeReader.cleanVideoSource(video);
        }
        if (typeof window.ZXingBrowser.BrowserCodeReader.releaseAllStreams === "function") {
          window.ZXingBrowser.BrowserCodeReader.releaseAllStreams();
        }
      } catch (_) {
        // Ignore cleanup errors
      }
    }
    stopVideoTracks();
    if (viewfinder) viewfinder.dataset.cameraState = "idle";
    if (torchBtn) {
      torchBtn.disabled = true;
      updateTorchUi(false);
    }
    if (pauseBtn) {
      pauseBtn.disabled = true;
    }
  }

  function mapCameraError(error) {
    const name = (error && error.name) || "";
    const message = (error && error.message) || "";
    if (message === "ZXING_LOAD_FAILED" || message === "ZXING_GLOBAL_MISSING" || message === "ZXING_BUNDLE_UNCONFIGURED") {
      return "QR scanner bundle could not load. Use the Asset ID field below.";
    }
    if (name === "NotAllowedError" || name === "PermissionDeniedError") {
      return "Camera access was denied. Allow camera permission in browser settings, then tap Retry camera or type the Asset ID below.";
    }
    if (name === "NotFoundError" || name === "DevicesNotFoundError") {
      return "No camera was found on this device. Connect a webcam or type the Asset ID below.";
    }
    if (name === "NotReadableError" || name === "TrackStartError") {
      return "The camera is in use by another app. Close that app and tap Retry camera.";
    }
    if (name === "OverconstrainedError") {
      return "The selected camera is unavailable. Choose another camera or tap Retry camera.";
    }
    if (name === "SecurityError" || name === "TypeError") {
      return "Live camera scanning requires HTTPS or localhost. Type the Asset ID below.";
    }
    return "Unable to start the camera. Check permissions and tap Retry camera, or type the Asset ID below.";
  }

  async function populateCameraDevices(ZXing) {
    if (!cameraSelect || !cameraSelectWrap) return;
    try {
      let devices = [];
      if (ZXing.BrowserCodeReader && typeof ZXing.BrowserCodeReader.listVideoInputDevices === "function") {
        devices = await ZXing.BrowserCodeReader.listVideoInputDevices();
      } else if (navigator.mediaDevices && typeof navigator.mediaDevices.enumerateDevices === "function") {
        const all = await navigator.mediaDevices.enumerateDevices();
        devices = all.filter((d) => d.kind === "videoinput");
      }

      if (!devices || devices.length <= 1) {
        cameraSelectWrap.hidden = true;
        return;
      }

      const activeTrack = getActiveVideoTrack();
      const activeSettings = activeTrack && typeof activeTrack.getSettings === "function"
        ? activeTrack.getSettings()
        : {};
      const activeId = selectedDeviceId || activeSettings.deviceId || "";

      cameraSelect.innerHTML = "";
      devices.forEach((device, idx) => {
        const opt = document.createElement("option");
        opt.value = device.deviceId;
        opt.textContent = device.label || ("Camera " + (idx + 1));
        if (device.deviceId === activeId) opt.selected = true;
        cameraSelect.appendChild(opt);
      });
      cameraSelectWrap.hidden = false;
    } catch (_) {
      cameraSelectWrap.hidden = true;
    }
  }

  async function startCamera(deviceIdOverride) {
    const gen = ++sessionGen;
    showRetryButton(false);
    if (torchBtn) {
      torchBtn.disabled = true;
      updateTorchUi(false);
    }
    if (pauseBtn) pauseBtn.disabled = true;
    if (viewfinder) viewfinder.dataset.cameraState = "requesting";
    setStatus("Starting camera...", "info");

    if (!window.isSecureContext || !navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
      if (viewfinder) viewfinder.dataset.cameraState = "error";
      setStatus("Live camera scanning requires HTTPS or localhost. Type the Asset ID below.", "error");
      showRetryButton(true);
      return;
    }

    let ZXing;
    try {
      ZXing = await loadZxingBrowser();
    } catch (error) {
      if (gen !== sessionGen || !isOpen) return;
      if (viewfinder) viewfinder.dataset.cameraState = "error";
      setStatus(mapCameraError(error), "error");
      showRetryButton(true);
      return;
    }

    if (gen !== sessionGen || !isOpen) return;

    try {
      codeReader = new ZXing.BrowserQRCodeReader(undefined, {
        delayBetweenScanAttempts: 250,
        delayBetweenScanSuccess: 1500,
      });

      const onDecode = (result, error) => {
        if (gen !== sessionGen || !isOpen) return;
        if (result) {
          const text = typeof result.getText === "function" ? result.getText() : String(result);
          handleDecodedText(text);
          return;
        }
        if (error) {
          const errName = error.name || "";
          // NotFoundException fires on every frame without a QR code; ignore it.
          if (errName === "NotFoundException" || errName === "NotFoundException2") return;
          if (errName === "ChecksumException" || errName === "FormatException") {
            const now = Date.now();
            if (now - lastDecodeHintAt > DECODE_HINT_COOLDOWN_MS && !isPaused) {
              lastDecodeHintAt = now;
              setStatus("QR code unreadable — steady the camera or toggle flashlight.", "warning", 2400);
            }
          }
        }
      };

      const targetDevice = deviceIdOverride !== undefined ? deviceIdOverride : selectedDeviceId;
      let controls;
      if (targetDevice) {
        controls = await codeReader.decodeFromVideoDevice(targetDevice, video, onDecode);
      } else {
        controls = await codeReader.decodeFromConstraints(
          { audio: false, video: { facingMode: { ideal: "environment" } } },
          video,
          onDecode
        );
      }

      if (gen !== sessionGen || !isOpen) {
        if (controls && typeof controls.stop === "function") controls.stop();
        stopVideoTracks();
        return;
      }

      activeControls = controls;
      if (viewfinder) viewfinder.dataset.cameraState = isPaused ? "paused" : "live";
      if (torchBtn) torchBtn.disabled = false;
      if (pauseBtn) {
        pauseBtn.disabled = false;
        updatePauseUi();
      }
      setStatus(isPaused ? "Scanning paused. Tap Resume scan to continue." : "", "info");

      const track = getActiveVideoTrack();
      if (track) {
        track.addEventListener("ended", () => {
          if (gen !== sessionGen || !isOpen) return;
          teardownCamera();
          if (viewfinder) viewfinder.dataset.cameraState = "error";
          setStatus("Camera stream ended unexpectedly. Tap Retry camera.", "error");
          showRetryButton(true);
        }, { once: true });
      }

      await populateCameraDevices(ZXing);
    } catch (error) {
      if (gen !== sessionGen || !isOpen) return;
      teardownCamera();
      if (viewfinder) viewfinder.dataset.cameraState = "error";
      setStatus(mapCameraError(error), "error");
      showRetryButton(true);
    }
  }

  async function toggleTorch() {
    const track = getActiveVideoTrack();
    if (!track && !(activeControls && typeof activeControls.switchTorch === "function")) {
      setStatus("Wait for the camera to start before using the flashlight.", "warning", 2800);
      return;
    }

    const nextState = !torchEnabled;
    try {
      if (activeControls && typeof activeControls.switchTorch === "function") {
        await activeControls.switchTorch(nextState);
        updateTorchUi(nextState);
        setStatus("", "info");
        return;
      }
      if (!track || typeof track.getCapabilities !== "function" || !track.getCapabilities().torch) {
        setStatus("Flashlight is not available on this camera.", "warning", 2800);
        return;
      }
      await track.applyConstraints({ advanced: [{ torch: nextState }] });
      updateTorchUi(nextState);
      setStatus("", "info");
    } catch (_) {
      setStatus("Unable to toggle flashlight on this camera.", "warning", 2800);
    }
  }

  /* ---------- Debounce & Decode Routing ---------- */

  function isDebounced(rawText) {
    const now = Date.now();
    const lastSeen = recentScans.get(rawText);
    if (lastSeen && now - lastSeen < BATCH_DEBOUNCE_MS) {
      return true;
    }
    recentScans.set(rawText, now);
    // Keep map bounded
    if (recentScans.size > 100) {
      for (const [key, ts] of recentScans.entries()) {
        if (now - ts > BATCH_DEBOUNCE_MS * 2) recentScans.delete(key);
      }
    }
    return false;
  }

  function handleDecodedText(rawText) {
    const cleaned = (rawText || "").trim();
    if (!cleaned || isPaused || inFlightScan) return;
    if (workflow === "single" && pausedForSingleReview) return;
    if (isDebounced(cleaned)) return;

    lastDecodedPayload = cleaned;
    if (workflow === "batch") {
      resolveForBatch(cleaned);
    } else {
      resolveForSingle(cleaned);
    }
  }

  /* ---------- Single-Scan Flow ---------- */

  async function resolveForSingle(rawPayload) {
    if (!resultSlot) return;
    inFlightScan = true;
    pausedForSingleReview = true;
    if (viewfinder && viewfinder.dataset.cameraState === "live") {
      viewfinder.dataset.cameraState = "paused";
    }
    setStatus("Checking asset...", "info");

    try {
      const formData = new URLSearchParams();
      formData.set("raw_payload", rawPayload);
      formData.set("mode", currentMode());
      formData.set("workflow", "single");

      const response = await fetch(RESOLVE_URL, {
        method: "POST",
        headers: {
          "Content-Type": "application/x-www-form-urlencoded",
          "HX-Request": "true",
          "X-CSRFToken": getCsrfToken(),
        },
        body: formData.toString(),
        credentials: "same-origin",
      });

      const html = await response.text();
      resultSlot.innerHTML = html;
      if (window.htmx && typeof window.htmx.process === "function") {
        window.htmx.process(resultSlot);
      }

      if (response.ok) {
        setStatus("Asset loaded. Review details below.", "success", 2400);
      } else if (response.status === 403) {
        setStatus("Signed QR label required for this action.", "error", 3200);
      } else if (response.status === 404) {
        setStatus("Asset not found.", "warning", 2800);
      } else {
        setStatus("Unable to resolve scanned label.", "error", 3200);
      }
    } catch (_) {
      setStatus("Network error while resolving asset. Check connection and retry.", "error");
      pausedForSingleReview = false;
      if (viewfinder && activeControls) viewfinder.dataset.cameraState = "live";
    } finally {
      inFlightScan = false;
    }
  }

  async function submitSingleActionForm(form) {
    if (!resultSlot) return;
    const submitBtn = form.querySelector('button[type="submit"]');
    if (submitBtn) submitBtn.disabled = true;

    const idemKey = form.dataset.pendingIdemKey || generateUuid();
    form.dataset.pendingIdemKey = idemKey;

    const payload = new URLSearchParams(new FormData(form));
    const url = form.dataset.actionUrl || ACTION_URL;
    setStatus("Submitting action...", "info");

    try {
      const response = await fetch(url, {
        method: "POST",
        headers: {
          "Content-Type": "application/x-www-form-urlencoded",
          "HX-Request": "true",
          "Idempotency-Key": idemKey,
          "X-CSRFToken": getCsrfToken(),
        },
        body: payload.toString(),
        credentials: "same-origin",
      });

      const html = await response.text();
      resultSlot.innerHTML = html;
      if (window.htmx && typeof window.htmx.process === "function") {
        window.htmx.process(resultSlot);
      }

      if (response.ok) {
        const replayed = response.headers.get("X-Idempotent-Replay") === "true";
        setStatus(replayed ? "Action already recorded (replayed)." : "Action recorded.", "success", 2800);
      } else if (response.status === 409) {
        setStatus("Version conflict — reload latest record and retry.", "warning");
      } else if (response.status === 403) {
        setStatus("Security verification failed for this QR label.", "error");
      } else {
        setStatus("Action could not be completed.", "error");
      }
    } catch (_) {
      setStatus("Network error while submitting. Tap confirm again to safely retry.", "error");
      if (submitBtn) submitBtn.disabled = false;
    }
  }

  function resumeSingleScanning() {
    pausedForSingleReview = false;
    if (resultSlot) resultSlot.innerHTML = "";
    if (!isPaused && activeControls && viewfinder) {
      viewfinder.dataset.cameraState = "live";
    }
    setStatus("", "info");
  }

  /* ---------- Batch-Scan Flow ---------- */

  function getBatchElements() {
    if (!batchSlot) return {};
    return {
      panel: batchSlot.querySelector("#scanner-batch-panel"),
      countEl: batchSlot.querySelector("#scanner-batch-count"),
      listEl: batchSlot.querySelector("#scanner-batch-list"),
      clearBtn: batchSlot.querySelector("#scanner-batch-clear"),
      submitBtn: batchSlot.querySelector("#scanner-batch-submit"),
      holderField: batchSlot.querySelector("#scanner-batch-holder-field"),
      holderSelect: batchSlot.querySelector("#scanner-batch-holder"),
      conditionField: batchSlot.querySelector("#scanner-batch-condition-field"),
      conditionSelect: batchSlot.querySelector("#scanner-batch-condition"),
      locationField: batchSlot.querySelector("#scanner-batch-location-field"),
      locationInput: batchSlot.querySelector("#scanner-batch-location"),
    };
  }

  async function ensureHoldersLoaded() {
    const { holderSelect } = getBatchElements();
    if (!holderSelect) return;
    if (holdersLoaded) {
      populateHolderOptions(holderSelect);
      return;
    }
    try {
      const resp = await fetch(HOLDERS_URL, {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      if (!resp.ok) return;
      const data = await resp.json();
      holdersCache = data.holders || [];
      holdersLoaded = true;
      populateHolderOptions(holderSelect);
    } catch (_) {
      // Non-fatal; user will be notified if submitting without a custodian
    }
  }

  function populateHolderOptions(selectEl) {
    const previous = selectEl.value;
    selectEl.innerHTML = '<option value="">Select a custodian</option>';
    holdersCache.forEach((holder) => {
      const opt = document.createElement("option");
      opt.value = String(holder.id);
      opt.textContent = holder.name + (holder.ministry ? " (" + holder.ministry + ")" : "");
      if (opt.value === previous) opt.selected = true;
      selectEl.appendChild(opt);
    });
  }

  function syncBatchParamVisibility() {
    const mode = currentMode();
    const { holderField, conditionField, locationField } = getBatchElements();
    if (holderField) holderField.hidden = mode !== "check-out";
    if (conditionField) conditionField.hidden = mode !== "check-in";
    if (locationField) locationField.hidden = mode !== "verify";
    if (mode === "check-out" && workflow === "batch") {
      ensureHoldersLoaded();
    }
  }

  function renderBatchQueue() {
    const { countEl, listEl, clearBtn, submitBtn } = getBatchElements();
    const count = batchQueue.size;
    if (countEl) {
      countEl.textContent = count === 1 ? "1 item queued" : count + " items queued";
    }
    if (clearBtn) clearBtn.disabled = count === 0;
    if (submitBtn) {
      submitBtn.disabled = count === 0;
      submitBtn.textContent = "Submit batch (" + count + ")";
    }
    if (!listEl) return;

    listEl.innerHTML = "";
    if (count === 0) {
      const empty = document.createElement("li");
      empty.className = "scanner-batch__empty";
      empty.textContent = "Scan signed QR labels in Check in, Check out, or Verify mode to build a batch.";
      listEl.appendChild(empty);
      return;
    }

    batchQueue.forEach((item) => {
      const li = document.createElement("li");
      li.className = "scanner-batch__item" + (item.conflictMessage ? " scanner-batch__item--conflict" : "");

      const info = document.createElement("div");
      info.className = "scanner-batch__item-info";

      const codeEl = document.createElement("strong");
      codeEl.textContent = item.unit_number + " · v" + item.version;
      info.appendChild(codeEl);

      const meta = document.createElement("span");
      meta.className = "scanner-batch__item-meta";
      meta.textContent = item.name + " · " + item.status_display + " · Verified QR";
      info.appendChild(meta);

      if (item.conflictMessage) {
        const err = document.createElement("span");
        err.className = "scanner-batch__item-error";
        err.textContent = item.conflictMessage;
        info.appendChild(err);
      }

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "scanner-batch__remove";
      removeBtn.textContent = "Remove";
      removeBtn.setAttribute("aria-label", "Remove " + item.unit_number + " from batch");
      removeBtn.dataset.batchRemoveUnit = item.unit_number;

      li.appendChild(info);
      li.appendChild(removeBtn);
      listEl.appendChild(li);
    });
  }

  async function resolveForBatch(rawPayload) {
    const mode = currentMode();
    if (!BATCH_MODES.has(mode)) {
      setStatus("Switch to Check in, Check out, or Verify mode for batch scanning.", "warning", 3000);
      return;
    }

    inFlightScan = true;
    setStatus("Verifying QR tag...", "info");
    try {
      const response = await fetch(RESOLVE_URL, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          "X-CSRFToken": getCsrfToken(),
        },
        body: JSON.stringify({
          raw_payload: rawPayload,
          mode,
          workflow: "batch",
        }),
        credentials: "same-origin",
      });
      const data = await response.json();

      if (!response.ok) {
        setStatus(data.message || "Tag rejected.", response.status === 404 ? "warning" : "error", 3500);
        return;
      }

      const asset = data.asset;
      if (!asset || !asset.unit_number) return;

      if (batchQueue.has(asset.unit_number)) {
        setStatus(asset.unit_number + " is already in the batch queue.", "warning", 2200);
        return;
      }

      batchQueue.set(asset.unit_number, {
        raw_payload: rawPayload,
        unit_number: asset.unit_number,
        name: asset.name,
        version: asset.version,
        status_display: asset.status_display,
        conflictMessage: "",
      });
      pendingBatchIdemKey = null;
      renderBatchQueue();
      setStatus("Added " + asset.unit_number + " (v" + asset.version + ") to batch.", "success", 2000);
    } catch (_) {
      setStatus("Network error while verifying tag.", "error", 3000);
    } finally {
      inFlightScan = false;
    }
  }

  async function submitBatch() {
    if (batchQueue.size === 0) return;
    const mode = currentMode();
    const { submitBtn, holderSelect, conditionSelect, locationInput } = getBatchElements();

    const payload = {
      mode,
      items: Array.from(batchQueue.values()).map((item) => ({
        raw_payload: item.raw_payload,
        expected_version: item.version,
      })),
    };
    if (mode === "check-out" && holderSelect) payload.holder_id = holderSelect.value;
    if (mode === "check-in" && conditionSelect) payload.return_condition = conditionSelect.value;
    if (mode === "verify" && locationInput) payload.location = locationInput.value;

    const idemKey = pendingBatchIdemKey || generateUuid();
    pendingBatchIdemKey = idemKey;

    if (submitBtn) submitBtn.disabled = true;
    setStatus("Submitting batch (" + batchQueue.size + ")...", "info");

    try {
      const response = await fetch(BATCH_URL, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          "Idempotency-Key": idemKey,
          "X-CSRFToken": getCsrfToken(),
        },
        body: JSON.stringify(payload),
        credentials: "same-origin",
      });
      const data = await response.json();

      if (response.ok) {
        const replayed = response.headers.get("X-Idempotent-Replay") === "true";
        batchQueue.clear();
        pendingBatchIdemKey = null;
        renderBatchQueue();
        setStatus(
          (data.message || "Batch completed.") + (replayed ? " (Replayed)" : ""),
          "success",
          3600
        );
        return;
      }

      if (response.status === 409) {
        pendingBatchIdemKey = null;
        const conflicts = data.conflicts || [];
        conflicts.forEach((conflict) => {
          const item = batchQueue.get(conflict.unit_number);
          if (!item) return;
          if (conflict.current_version) {
            item.conflictMessage =
              "Updated to v" + conflict.current_version + " (was v" + conflict.expected_version + "). Review & submit again.";
            item.version = conflict.current_version;
            if (conflict.asset && conflict.asset.status_display) {
              item.status_display = conflict.asset.status_display;
            }
          } else {
            item.conflictMessage = conflict.message || "State conflict — remove or resolve.";
          }
        });
        renderBatchQueue();
        setStatus(data.message || "Version conflict detected. Versions refreshed — review and retry.", "warning");
        return;
      }

      pendingBatchIdemKey = null;
      setStatus(data.message || "Batch submission blocked.", "error");
    } catch (_) {
      setStatus("Network error while submitting batch. Tap Submit again to safely retry.", "error");
    } finally {
      if (submitBtn) submitBtn.disabled = batchQueue.size === 0;
    }
  }

  /* ---------- Workflow & Mode Sync ---------- */

  function setWorkflow(nextWorkflow) {
    workflow = nextWorkflow === "batch" ? "batch" : "single";
    overlay.dataset.scanWorkflow = workflow;

    if (workflowToggle) {
      workflowToggle.querySelectorAll("[data-workflow-option]").forEach((btn) => {
        const active = btn.dataset.workflowOption === workflow;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-pressed", String(active));
      });
    }

    const { panel } = getBatchElements();
    if (panel) panel.hidden = workflow !== "batch";

    if (workflow === "batch") {
      if (resultSlot) resultSlot.innerHTML = "";
      pausedForSingleReview = false;
      if (!BATCH_MODES.has(currentMode())) {
        overlay.dispatchEvent(new CustomEvent("snapbox:scanner:set-mode", { detail: { mode: "verify" } }));
        setStatus("Batch mode switched to Verify. Scan signed QR labels.", "info", 2800);
      }
      syncBatchParamVisibility();
      renderBatchQueue();
      if (!isPaused && activeControls && viewfinder) {
        viewfinder.dataset.cameraState = "live";
      }
    } else {
      setStatus("", "info");
    }
  }

  /* ---------- Event Wiring ---------- */

  overlay.addEventListener("snapbox:scanner:open", function (event) {
    isOpen = true;
    isPaused = false;
    pausedForSingleReview = false;
    recentScans.clear();
    if (resultSlot) resultSlot.innerHTML = "";
    const requestedWorkflow = event.detail && event.detail.workflow;
    setWorkflow(requestedWorkflow || "single");
    updatePauseUi();
    startCamera();
  });

  overlay.addEventListener("snapbox:scanner:close", function () {
    isOpen = false;
    isPaused = false;
    pausedForSingleReview = false;
    teardownCamera();
    setStatus("", "info");
  });

  overlay.addEventListener("snapbox:scanner:modechange", function () {
    if (workflow === "batch") {
      syncBatchParamVisibility();
      if (!BATCH_MODES.has(currentMode())) {
        setStatus("Batch commit applies to Check in, Check out, and Verify modes.", "warning", 2800);
      }
    } else if (pausedForSingleReview && lastDecodedPayload) {
      resolveForSingle(lastDecodedPayload);
    }
  });

  if (workflowToggle) {
    workflowToggle.addEventListener("click", function (event) {
      const btn = event.target.closest("[data-workflow-option]");
      if (!btn) return;
      setWorkflow(btn.dataset.workflowOption);
    });
  }

  if (torchBtn) {
    torchBtn.addEventListener("click", toggleTorch);
  }

  if (pauseBtn) {
    pauseBtn.addEventListener("click", function () {
      isPaused = !isPaused;
      updatePauseUi();
      if (viewfinder && activeControls) {
        viewfinder.dataset.cameraState = isPaused ? "paused" : "live";
      }
      setStatus(isPaused ? "Scanning paused. Tap Resume scan to continue." : "", "info");
    });
  }

  if (retryBtn) {
    retryBtn.addEventListener("click", function () {
      startCamera(selectedDeviceId);
    });
  }

  if (cameraSelect) {
    cameraSelect.addEventListener("change", function () {
      selectedDeviceId = cameraSelect.value;
      if (isOpen) {
        teardownCamera();
        startCamera(selectedDeviceId);
      }
    });
  }

  if (lookupForm && assetIdInput) {
    lookupForm.addEventListener("submit", function (event) {
      const value = assetIdInput.value.trim();
      if (!value) {
        event.preventDefault();
        setStatus("Enter an asset ID such as MNL-00001.", "warning", 2600);
        assetIdInput.focus();
        return;
      }
      event.preventDefault();
      lastDecodedPayload = value;
      if (workflow === "batch") {
        resolveForBatch(value);
      } else {
        resolveForSingle(value);
      }
    });
  }

  overlay.addEventListener("click", function (event) {
    const target = event.target;

    const resumeTrigger = target.closest("[data-scanner-resume-scan], [data-scanner-clear-result]");
    if (resumeTrigger) {
      resumeSingleScanning();
      return;
    }

    const switchModeBtn = target.closest("[data-scanner-switch-mode]");
    if (switchModeBtn) {
      const nextMode = switchModeBtn.dataset.scannerSwitchMode;
      overlay.dispatchEvent(new CustomEvent("snapbox:scanner:set-mode", { detail: { mode: nextMode } }));
      if (lastDecodedPayload) resolveForSingle(lastDecodedPayload);
      return;
    }

    const reloadRetryBtn = target.closest("[data-scanner-reload-retry]");
    if (reloadRetryBtn && lastDecodedPayload) {
      resolveForSingle(lastDecodedPayload);
      return;
    }

    const removeBtn = target.closest("[data-batch-remove-unit]");
    if (removeBtn) {
      batchQueue.delete(removeBtn.dataset.batchRemoveUnit);
      pendingBatchIdemKey = null;
      renderBatchQueue();
      return;
    }

    if (target.closest("#scanner-batch-clear")) {
      batchQueue.clear();
      pendingBatchIdemKey = null;
      renderBatchQueue();
      setStatus("Batch queue cleared.", "info", 2000);
      return;
    }

    if (target.closest("#scanner-batch-submit")) {
      submitBatch();
    }
  });

  overlay.addEventListener("submit", function (event) {
    const singleForm = event.target.closest("[data-scanner-single-form]");
    if (!singleForm) return;
    event.preventDefault();
    submitSingleActionForm(singleForm);
  });

  /* ---------- Lifecycle Teardown (Visibility, Pagehide, HTMX Swap) ---------- */

  document.addEventListener("visibilitychange", function () {
    if (!isOpen) return;
    if (document.hidden) {
      teardownCamera();
    } else if (!isPaused) {
      startCamera(selectedDeviceId);
    }
  });

  window.addEventListener("pagehide", teardownCamera);

  document.body.addEventListener("htmx:beforeSwap", function (event) {
    if (!isOpen) return;
    const swapTarget = event.detail && event.detail.target;
    // Do not tear down camera when swapping internal scanner feedback slots.
    if (swapTarget && overlay.contains(swapTarget)) return;
    teardownCamera();
  });

  document.body.addEventListener("htmx:beforeCleanupElement", function (event) {
    const elt = event.detail && event.detail.elt;
    if (elt && (elt === overlay || elt.contains(overlay))) {
      teardownCamera();
    }
  });
})();
