/**
 * Operations QR Scanner Module (@zxing/browser)
 *
 * Isolates camera lifecycle, @zxing/browser QR decoding, desktop device switching,
 * pause/resume, debounce, and HTMX/Fetch submission with Idempotency-Key headers
 * inside `operations`. Contains zero domain business logic (HMAC verification,
 * RBAC permissions, OCC checks, and custody transitions are enforced server-side).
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
  const ENCODE_OPTIONS_URL =
    overlay.dataset.encodeOptionsUrl || "/operations/scanner/encode-options/";
  const ZXING_SRC = overlay.dataset.zxingSrc || "";

  const DECODE_INTERVAL_MS = 160;
  const BATCH_DEBOUNCE_MS = 3000;
  const DECODE_HINT_COOLDOWN_MS = 2500;
  const MAX_CANVAS_DIM = 960;
  const TRY_HARDER_HINT_KEY = 3; // DecodeHintType.TRY_HARDER in @zxing/library
  const BATCH_MODES = new Set(["encode", "check-in", "check-out", "verify"]);
  const OFFLINE_META_KEY = "snapbox_offline_meta_v1";

  function offlineQueue() {
    return window.SnapBoxOfflineQueue || null;
  }

  function timedFetch(url, options, timeoutMs) {
    const q = offlineQueue();
    if (q && typeof q.fetchWithTimeout === "function") {
      return q.fetchWithTimeout(url, options, timeoutMs);
    }
    return fetch(url, options);
  }

  function readOfflineMeta() {
    try {
      const raw = window.localStorage.getItem(OFFLINE_META_KEY);
      const parsed = raw ? JSON.parse(raw) : {};
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch (_) {
      return {};
    }
  }

  function writeOfflineMeta(patch) {
    try {
      const next = { ...readOfflineMeta(), ...patch };
      window.localStorage.setItem(OFFLINE_META_KEY, JSON.stringify(next));
    } catch (_) {
      // Ignore quota errors
    }
  }

  function parseDisplayCode(rawPayload) {
    const q = offlineQueue();
    if (q && typeof q.parseDisplayCode === "function") {
      return q.parseDisplayCode(rawPayload);
    }
    return String(rawPayload || "").trim().slice(0, 40);
  }

  let zxingLoadPromise = null;
  let codeReader = null;
  let cameraStream = null;
  let decodeTimer = null;
  let scanCanvas = null;
  let scanCtx = null;
  let decodeTick = 0;
  let sessionGen = 0;
  let isOpen = false;
  let isPaused = false;
  let pausedForSingleReview = false;
  let torchEnabled = false;
  let selectedDeviceId = "";
  let workflow = overlay.dataset.scanWorkflow === "batch" ? "batch" : "single";
  let lastDecodedPayload = "";
  let lastInputSource = "qr";
  let inFlightScan = false;
  let lastDecodeHintAt = 0;
  let statusTimer = null;
  let linkSearchTimer = null;
  let holdersLoaded = false;
  let holdersCache = [];
  let categoriesLoaded = false;
  let categoriesCache = [];
  let locationsCache = [];

  // Map<code, { raw_payload, unit_number, name, version, status_display, is_unlinked, conflictMessage? }>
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
        // Ignore malformed attribute JSON
      }
    }
    return "";
  }

  function isReadOnly() {
    return (
      overlay.dataset.scannerReadonly === "true" ||
      document.documentElement.dataset.theme === "admin"
    );
  }

  function currentMode() {
    if (isReadOnly()) return "view";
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

  function showRejectionCard(title, message, scannedPreview) {
    if (!resultSlot) return;
    resultSlot.innerHTML = "";
    const card = document.createElement("div");
    card.className = "scanner-feedback scanner-feedback--error";
    card.setAttribute("role", "alert");
    card.setAttribute("aria-live", "assertive");

    const head = document.createElement("div");
    head.className = "scanner-feedback__head";
    const badge = document.createElement("span");
    badge.className = "scanner-badge scanner-badge--error";
    badge.textContent = title || "QR Not Accepted";
    head.appendChild(badge);
    if (scannedPreview) {
      const codeEl = document.createElement("strong");
      codeEl.className = "scanner-feedback__code";
      codeEl.textContent = scannedPreview;
      head.appendChild(codeEl);
    }
    card.appendChild(head);

    const msgEl = document.createElement("p");
    msgEl.className = "scanner-feedback__message";
    msgEl.textContent = message;
    card.appendChild(msgEl);

    const actions = document.createElement("div");
    actions.className = "scanner-feedback__actions";
    const dismissBtn = document.createElement("button");
    dismissBtn.type = "button";
    dismissBtn.className = "scanner-action-btn";
    dismissBtn.dataset.scannerClearResult = "true";
    dismissBtn.textContent = "Dismiss";
    actions.appendChild(dismissBtn);
    card.appendChild(actions);

    resultSlot.appendChild(card);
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
    const stream = cameraStream || (video && video.srcObject);
    if (!stream || typeof stream.getVideoTracks !== "function") return null;
    return stream.getVideoTracks()[0] || null;
  }

  function stopStreamTracks(stream) {
    if (!stream || typeof stream.getTracks !== "function") return;
    stream.getTracks().forEach((track) => {
      try {
        track.stop();
      } catch (_) {
        // Best-effort track teardown
      }
    });
  }

  /* ---------- @zxing/browser Loader & Canvas Decode Loop ---------- */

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
            zxingLoadPromise = null;
            reject(new Error("ZXING_GLOBAL_MISSING"));
          }
        }, { once: true });
        existing.addEventListener("error", () => {
          zxingLoadPromise = null;
          reject(new Error("ZXING_LOAD_FAILED"));
        }, { once: true });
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

  function stopDecodeLoop() {
    window.clearTimeout(decodeTimer);
    decodeTimer = null;
  }

  function ensureScanCanvas(width, height) {
    if (!scanCanvas) {
      scanCanvas = document.createElement("canvas");
      scanCtx = scanCanvas.getContext("2d", { willReadFrequently: true }) || scanCanvas.getContext("2d");
    }
    if (scanCanvas.width !== width || scanCanvas.height !== height) {
      scanCanvas.width = width;
      scanCanvas.height = height;
    }
    return scanCanvas;
  }

  function decodeCurrentVideoFrame() {
    if (!codeReader || !video || video.readyState < 2) return;
    const vw = video.videoWidth;
    const vh = video.videoHeight;
    if (!vw || !vh) return;

    // Alternate full-frame and center-square crop so both arm's-length and close-up 30x40mm labels decode fast.
    decodeTick += 1;
    const useCenterCrop = decodeTick % 2 === 1;
    let sx = 0;
    let sy = 0;
    let sw = vw;
    let sh = vh;
    if (useCenterCrop) {
      const side = Math.round(Math.min(vw, vh) * 0.72);
      sx = Math.round((vw - side) / 2);
      sy = Math.round((vh - side) / 2);
      sw = side;
      sh = side;
    }

    const scale = Math.min(1, MAX_CANVAS_DIM / Math.max(sw, sh));
    const dw = Math.max(1, Math.round(sw * scale));
    const dh = Math.max(1, Math.round(sh * scale));

    const canvas = ensureScanCanvas(dw, dh);
    if (!scanCtx) return;
    scanCtx.drawImage(video, sx, sy, sw, sh, 0, 0, dw, dh);

    try {
      const result = codeReader.decodeFromCanvas(canvas);
      if (result) {
        const text = typeof result.getText === "function" ? result.getText() : String(result);
        handleDecodedText(text, "qr");
      }
    } catch (error) {
      const errName = (error && error.name) || "";
      if (errName === "NotFoundException" || errName === "NotFoundException2") return;
      if (errName === "ChecksumException" || errName === "FormatException") {
        const now = Date.now();
        if (now - lastDecodeHintAt > DECODE_HINT_COOLDOWN_MS && !isPaused) {
          lastDecodeHintAt = now;
          setStatus("QR code unreadable — hold steady or toggle flashlight.", "warning", 2400);
        }
      }
    }
  }

  function scheduleNextDecode(gen) {
    stopDecodeLoop();
    if (gen !== sessionGen || !isOpen || !cameraStream || !codeReader) return;
    decodeTimer = window.setTimeout(() => {
      if (gen !== sessionGen || !isOpen || !cameraStream) return;
      if (!isPaused && !inFlightScan && !(workflow === "single" && pausedForSingleReview)) {
        decodeCurrentVideoFrame();
      }
      scheduleNextDecode(gen);
    }, DECODE_INTERVAL_MS);
  }

  function teardownCamera() {
    sessionGen += 1;
    stopDecodeLoop();
    window.clearTimeout(statusTimer);

    const stream = cameraStream;
    cameraStream = null;
    stopStreamTracks(stream);
    if (video && video.srcObject && video.srcObject !== stream) {
      stopStreamTracks(video.srcObject);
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
    if (video) {
      try {
        video.pause();
      } catch (_) {
        // Ignore pause errors
      }
      video.srcObject = null;
    }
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

  async function requestCameraStream(targetDevice) {
    const mediaDevices = navigator.mediaDevices;
    const primaryVideo = targetDevice
      ? { deviceId: { exact: targetDevice }, width: { ideal: 1280 }, height: { ideal: 720 } }
      : { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } };
    try {
      return await mediaDevices.getUserMedia({ audio: false, video: primaryVideo });
    } catch (err) {
      if (err && (err.name === "OverconstrainedError" || err.name === "NotFoundError")) {
        const fallbackVideo = targetDevice
          ? { deviceId: { exact: targetDevice } }
          : { facingMode: "environment" };
        try {
          return await mediaDevices.getUserMedia({ audio: false, video: fallbackVideo });
        } catch (_) {
          return await mediaDevices.getUserMedia({ audio: false, video: true });
        }
      }
      throw err;
    }
  }

  function waitForVideoDimensions(videoEl, timeoutMs) {
    if (videoEl.videoWidth > 0 && videoEl.videoHeight > 0) {
      return Promise.resolve();
    }
    return new Promise((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        videoEl.removeEventListener("loadedmetadata", finish);
        videoEl.removeEventListener("canplay", finish);
        window.clearTimeout(timer);
        resolve();
      };
      const timer = window.setTimeout(finish, timeoutMs || 3000);
      videoEl.addEventListener("loadedmetadata", finish, { once: true });
      videoEl.addEventListener("canplay", finish, { once: true });
    });
  }

  async function populateCameraDevices(ZXing) {
    if (!cameraSelect || !cameraSelectWrap) return;
    try {
      let devices = [];
      if (ZXing && ZXing.BrowserCodeReader && typeof ZXing.BrowserCodeReader.listVideoInputDevices === "function") {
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
    stopDecodeLoop();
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

    let stream = null;
    try {
      const targetDevice = deviceIdOverride !== undefined ? deviceIdOverride : selectedDeviceId;
      // Start camera stream and load @zxing/browser in parallel for fast startup.
      const [acquiredStream, ZXing] = await Promise.all([
        requestCameraStream(targetDevice),
        loadZxingBrowser(),
      ]);
      stream = acquiredStream;

      if (gen !== sessionGen || !isOpen) {
        stopStreamTracks(stream);
        return;
      }

      const track = stream.getVideoTracks()[0];
      if (!track) throw new Error("The camera stream has no video track.");

      cameraStream = stream;
      video.srcObject = stream;
      await video.play();
      await waitForVideoDimensions(video, 2500);

      if (gen !== sessionGen || !isOpen) {
        stopStreamTracks(stream);
        if (cameraStream === stream) cameraStream = null;
        return;
      }

      const hints = new Map();
      hints.set(TRY_HARDER_HINT_KEY, true);
      codeReader = new ZXing.BrowserQRCodeReader(hints);

      if (viewfinder) viewfinder.dataset.cameraState = isPaused ? "paused" : "live";
      if (torchBtn) torchBtn.disabled = false;
      if (pauseBtn) {
        pauseBtn.disabled = false;
        updatePauseUi();
      }
      if (isPaused) {
        try {
          video.pause();
        } catch (_) {
          // Ignore
        }
        setStatus("Scanning paused. Tap Resume scan to continue.", "info");
      } else {
        setStatus("", "info");
      }

      track.addEventListener("ended", () => {
        if (gen !== sessionGen || !isOpen) return;
        teardownCamera();
        if (viewfinder) viewfinder.dataset.cameraState = "error";
        setStatus("Camera stream ended unexpectedly. Tap Retry camera.", "error");
        showRetryButton(true);
      }, { once: true });

      scheduleNextDecode(gen);
      await populateCameraDevices(ZXing);
    } catch (error) {
      if (stream) stopStreamTracks(stream);
      if (cameraStream === stream) cameraStream = null;
      if (gen !== sessionGen || !isOpen) return;
      teardownCamera();
      if (viewfinder) viewfinder.dataset.cameraState = "error";
      setStatus(mapCameraError(error), "error");
      showRetryButton(true);
    }
  }

  async function toggleTorch() {
    const track = getActiveVideoTrack();
    if (!track) {
      setStatus("Wait for the camera to start before using the flashlight.", "warning", 2800);
      return;
    }

    const nextState = !torchEnabled;
    try {
      if (typeof track.getCapabilities !== "function" || !track.getCapabilities().torch) {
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

  function releaseCameraAndPause(statusMessage) {
    teardownCamera();
    isPaused = true;
    updatePauseUi();
    if (pauseBtn) pauseBtn.disabled = false;
    if (viewfinder) viewfinder.dataset.cameraState = "paused";
    setStatus(
      statusMessage || "Camera paused and released. Tap Resume scan to continue.",
      "info"
    );
  }

  function togglePause() {
    if (!isOpen) return;
    if (!isPaused) {
      releaseCameraAndPause("Scanning paused and camera released. Tap Resume scan to continue.");
      return;
    }
    isPaused = false;
    pausedForSingleReview = false;
    recentScans.clear();
    updatePauseUi();
    if (!cameraStream) {
      startCamera(selectedDeviceId);
      return;
    }
    video.play().catch(() => {});
    if (viewfinder) viewfinder.dataset.cameraState = "live";
    setStatus("", "info");
    scheduleNextDecode(sessionGen);
  }

  /* ---------- Debounce & Decode Routing ---------- */

  function isDebounced(rawText) {
    const now = Date.now();
    const lastSeen = recentScans.get(rawText);
    if (lastSeen && now - lastSeen < BATCH_DEBOUNCE_MS) {
      return true;
    }
    recentScans.set(rawText, now);
    if (recentScans.size > 100) {
      for (const [key, ts] of recentScans.entries()) {
        if (now - ts > BATCH_DEBOUNCE_MS * 2) recentScans.delete(key);
      }
    }
    return false;
  }

  function handleDecodedText(rawText, inputSource) {
    const cleaned = (rawText || "").trim();
    if (!cleaned || isPaused || inFlightScan) return;
    if (workflow === "single" && pausedForSingleReview) return;
    if (isDebounced(cleaned)) return;

    lastDecodedPayload = cleaned;
    lastInputSource = inputSource || "qr";
    if (workflow === "batch") {
      resolveForBatch(cleaned, lastInputSource);
    } else {
      resolveForSingle(cleaned, lastInputSource);
    }
  }

  /* ---------- Remote Option Loaders (Holders & Encode Categories/Assets) ---------- */

  async function loadHoldersInto(selectEl) {
    if (!selectEl) return;
    if (!holdersLoaded) {
      try {
        const resp = await timedFetch(HOLDERS_URL, {
          headers: { Accept: "application/json" },
          credentials: "same-origin",
        });
        if (resp.ok) {
          const data = await resp.json();
          holdersCache = data.holders || [];
          holdersLoaded = true;
          writeOfflineMeta({ holders: holdersCache });
        }
      } catch (_) {
        const cached = readOfflineMeta().holders;
        if (Array.isArray(cached) && cached.length) {
          holdersCache = cached;
        } else {
          return;
        }
      }
    }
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

  async function loadEncodeOptions() {
    if (categoriesLoaded) return true;
    try {
      const resp = await timedFetch(ENCODE_OPTIONS_URL, {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      if (resp.ok) {
        const data = await resp.json();
        categoriesCache = data.categories || [];
        locationsCache = data.locations || [];
        categoriesLoaded = true;
        writeOfflineMeta({ categories: categoriesCache, locations: locationsCache });
        return true;
      }
    } catch (_) {
      const meta = readOfflineMeta();
      if (Array.isArray(meta.categories) && meta.categories.length) {
        categoriesCache = meta.categories;
      }
      if (Array.isArray(meta.locations) && meta.locations.length) {
        locationsCache = meta.locations;
      }
      return categoriesCache.length > 0 || locationsCache.length > 0;
    }
    return false;
  }

  function populateLocationsSelect(selectEl, placeholderLabel) {
    if (!selectEl || !locationsCache.length) return;
    if (selectEl.options.length > 1) return; // Already server-rendered on desktop shell.
    const previous = selectEl.value;
    selectEl.innerHTML = `<option value="">${placeholderLabel}</option>`;
    locationsCache.forEach((locName) => {
      const opt = document.createElement("option");
      opt.value = locName;
      opt.textContent = locName;
      if (opt.value === previous) opt.selected = true;
      selectEl.appendChild(opt);
    });
  }

  async function loadEncodeCategoriesInto(selectEl) {
    if (!selectEl) return;
    if (!categoriesLoaded) {
      const ok = await loadEncodeOptions();
      if (!ok) return;
    }
    const previous = selectEl.value;
    selectEl.innerHTML = '<option value="">Select category</option>';
    categoriesCache.forEach((cat) => {
      const opt = document.createElement("option");
      opt.value = String(cat.id);
      opt.textContent = cat.name;
      if (opt.value === previous) opt.selected = true;
      selectEl.appendChild(opt);
    });
  }

  async function loadBatchLocationsInto(selectEl, placeholderLabel) {
    if (!selectEl || selectEl.options.length > 1) return;
    if (!categoriesLoaded) {
      await loadEncodeOptions();
    }
    populateLocationsSelect(selectEl, placeholderLabel);
  }

  async function refreshLinkableAssetOptions(query, selectEl, versionInput) {
    if (!selectEl) return;
    try {
      const params = new URLSearchParams();
      if (query) params.set("q", query);
      const resp = await fetch(ENCODE_OPTIONS_URL + "?" + params.toString(), {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      if (!resp.ok) return;
      const data = await resp.json();
      const assets = data.assets || [];
      const previous = selectEl.value;
      selectEl.innerHTML = '<option value="">Select an existing asset</option>';
      assets.forEach((item) => {
        const opt = document.createElement("option");
        opt.value = String(item.id);
        opt.dataset.version = String(item.version);
        const tagLabel = item.unit_number ? " (" + item.unit_number + ")" : " (Un-tagged)";
        const locLabel = item.location ? " · " + item.location : "";
        opt.textContent = item.name + tagLabel + locLabel;
        if (opt.value === previous) opt.selected = true;
        selectEl.appendChild(opt);
      });
      syncSelectedLinkVersion(selectEl, versionInput);
    } catch (_) {
      // Keep current options on transient search error
    }
  }

  function syncSelectedLinkVersion(selectEl, versionInput) {
    if (!selectEl || !versionInput) return;
    const selectedOpt = selectEl.options[selectEl.selectedIndex];
    versionInput.value = (selectedOpt && selectedOpt.dataset && selectedOpt.dataset.version) || "";
  }

  function escapeHtml(value) {
    return String(value || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showQueuedOfflineCard(mode, code, idemKey, extraMessage) {
    if (!resultSlot) return;
    const shortKey = String(idemKey || "").slice(0, 8);
    resultSlot.innerHTML = `
      <div class="scanner-feedback scanner-feedback--warning" role="status" aria-live="polite" data-offline-queued>
        <div class="scanner-feedback__head">
          <span class="scanner-badge scanner-badge--pending">Queued offline · Pending sync</span>
          <strong class="scanner-feedback__code">${escapeHtml(code || "Scan")}</strong>
        </div>
        <p class="scanner-feedback__message">
          ${escapeHtml(
            extraMessage ||
              `Saved ${mode} locally (key ${shortKey}…). It will replay automatically when you reconnect, with server-side HMAC and version checks.`
          )}
        </p>
        <div class="scanner-feedback__actions">
          <button type="button" class="scanner-action-btn scanner-action-btn--primary" data-offline-sync-now>Sync now</button>
          <button type="button" class="scanner-action-btn" data-scanner-resume-scan>Scan next</button>
        </div>
      </div>
    `;
  }

  function showOfflineSingleCaptureForm(rawPayload, mode) {
    if (!resultSlot) return;
    const displayCode = parseDisplayCode(rawPayload);
    if (mode === "view" || isReadOnly()) {
      resultSlot.innerHTML = `
        <div class="scanner-feedback scanner-feedback--warning" role="status" aria-live="polite">
          <div class="scanner-feedback__head">
            <span class="scanner-badge scanner-badge--pending">Offline</span>
            <strong class="scanner-feedback__code">${escapeHtml(displayCode)}</strong>
          </div>
          <p class="scanner-feedback__message">Live lookup is unavailable while offline. Reconnect to view current asset details.</p>
          <div class="scanner-feedback__actions">
            <button type="button" class="scanner-action-btn scanner-action-btn--primary" data-scanner-reload-retry>Retry</button>
            <button type="button" class="scanner-action-btn" data-scanner-resume-scan>Scan next</button>
          </div>
        </div>
      `;
      return;
    }

    let modeFieldsHtml = "";
    if (mode === "check-out") {
      modeFieldsHtml = `
        <label class="scanner-field">
          <span>Custodian</span>
          <select name="holder_id" required data-holders-select>
            <option value="">Select a custodian</option>
          </select>
        </label>
        <label class="scanner-field">
          <span>Assignment type</span>
          <select name="assignment_type">
            <option value="standard" selected>Standard checkout</option>
            <option value="event">Event / ministry use</option>
            <option value="long_term">Long-term custody</option>
          </select>
        </label>
      `;
    } else if (mode === "check-in") {
      modeFieldsHtml = `
        <label class="scanner-field">
          <span>Return condition</span>
          <select name="return_condition">
            <option value="good" selected>Good</option>
            <option value="fair">Fair</option>
            <option value="needs_repair">Needs repair (mark unusable)</option>
            <option value="damaged">Damaged (mark unusable)</option>
          </select>
        </label>
      `;
    } else if (mode === "verify") {
      modeFieldsHtml = `
        <label class="scanner-field">
          <span>Audit result</span>
          <select name="audit_status">
            <option value="pass" selected>Pass — asset present &amp; intact</option>
            <option value="fail">Fail — issue / discrepancy found</option>
          </select>
        </label>
        <label class="scanner-field">
          <span>Audit notes (optional)</span>
          <input type="text" name="notes" placeholder="Offline audit note">
        </label>
      `;
    } else if (mode === "encode") {
      modeFieldsHtml = `
        <input type="hidden" name="encode_op" value="create">
        <label class="scanner-field">
          <span>Asset name</span>
          <input type="text" name="name" placeholder="e.g. Shure SM58" required>
        </label>
        <label class="scanner-field">
          <span>Brand / Model</span>
          <input type="text" name="model" placeholder="Optional model">
        </label>
        <label class="scanner-field">
          <span>Category</span>
          <select name="category_id" required data-categories-select>
            <option value="">Select category</option>
          </select>
        </label>
      `;
    }

    resultSlot.innerHTML = `
      <div class="scanner-feedback scanner-feedback--warning" role="region" aria-label="Queue scan offline">
        <div class="scanner-feedback__head">
          <span class="scanner-badge scanner-badge--pending">Offline · Pending sync</span>
          <strong class="scanner-feedback__code">${escapeHtml(displayCode)}</strong>
        </div>
        <p class="scanner-feedback__message">No signal detected. Save this ${escapeHtml(mode)} action locally; the server will validate HMAC signature, role, and version on sync.</p>
        <form class="scanner-action-form" data-scanner-single-form data-offline-capture="1" data-action-url="${escapeHtml(ACTION_URL)}">
          <input type="hidden" name="mode" value="${escapeHtml(mode)}">
          <input type="hidden" name="raw_payload" value="${escapeHtml(rawPayload)}">
          ${modeFieldsHtml}
          <div class="scanner-feedback__actions">
            <button type="submit" class="scanner-action-btn scanner-action-btn--primary">Queue offline for sync</button>
            <button type="button" class="scanner-action-btn" data-scanner-resume-scan>Cancel</button>
          </div>
        </form>
      </div>
    `;

    const holderSelect = resultSlot.querySelector("[data-holders-select]");
    if (holderSelect) loadHoldersInto(holderSelect);
    const categorySelect = resultSlot.querySelector("[data-categories-select]");
    if (categorySelect) loadEncodeCategoriesInto(categorySelect);
  }

  /* ---------- Single-Scan Flow ---------- */

  async function resolveForSingle(rawPayload, inputSource) {
    if (!resultSlot) return;
    const mode = currentMode();
    if (navigator.onLine === false) {
      pausedForSingleReview = true;
      teardownCamera();
      if (pauseBtn) pauseBtn.disabled = false;
      if (viewfinder) viewfinder.dataset.cameraState = "paused";
      showOfflineSingleCaptureForm(rawPayload, mode);
      setStatus("Offline — ready to queue scan locally.", "warning", 3200);
      return;
    }

    inFlightScan = true;
    pausedForSingleReview = true;
    if (viewfinder && viewfinder.dataset.cameraState === "live") {
      viewfinder.dataset.cameraState = "paused";
    }
    if (window.SnapBoxSkeleton && typeof window.SnapBoxSkeleton.schedule === "function") {
      window.SnapBoxSkeleton.schedule(resultSlot, "scan-card", { inline: true });
    }
    setStatus("QR detected — validating...", "info");

    try {
      const formData = new URLSearchParams();
      formData.set("raw_payload", rawPayload);
      formData.set("mode", mode);
      formData.set("workflow", "single");
      formData.set("input_source", inputSource || lastInputSource || "qr");
      if (isReadOnly()) {
        formData.set("read_only", "true");
      }

      const headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "HX-Request": "true",
        "X-CSRFToken": getCsrfToken(),
      };
      if (isReadOnly()) {
        headers["X-Admin-Readonly"] = "true";
      }

      const response = await timedFetch(RESOLVE_URL, {
        method: "POST",
        headers,
        body: formData.toString(),
        credentials: "same-origin",
      });

      const hxRedirect = response.headers.get("HX-Redirect");
      if (hxRedirect || response.status === 204 || response.redirected) {
        const dest = hxRedirect || (response.redirected ? response.url : "") || "/accounts/login/";
        setStatus("Session expired — redirecting to sign in...", "warning");
        teardownCamera();
        window.location.assign(dest);
        return;
      }

      const html = await response.text();
      if (window.SnapBoxSkeleton && typeof window.SnapBoxSkeleton.clear === "function") {
        window.SnapBoxSkeleton.clear(resultSlot);
      }
      resultSlot.innerHTML = html;
      if (window.htmx && typeof window.htmx.process === "function") {
        window.htmx.process(resultSlot);
      }

      const singleHolderSelect = resultSlot.querySelector("[data-holders-select]");
      if (singleHolderSelect) {
        loadHoldersInto(singleHolderSelect);
      }

      const mismatchEl = resultSlot.querySelector("[data-custody-mismatch]");
      const unlinkedEl = resultSlot.querySelector('[data-resolution-state="unlinked"]');

      if (response.ok && mismatchEl) {
        setStatus("Custody status mismatch — review switch option below.", "warning", 3500);
      } else if (response.ok && unlinkedEl) {
        setStatus("Unlinked SnapBox label detected.", "info", 2800);
      } else if (response.ok) {
        setStatus("Asset loaded. Review details below.", "success", 2400);
      } else if (response.status === 422) {
        setStatus("QR code not accepted — not a valid SnapBox label.", "error", 4000);
      } else if (response.status === 403) {
        setStatus("QR code not accepted — invalid signature or role restricted.", "error", 4000);
      } else if (response.status === 404) {
        setStatus("Asset or label code not found.", "warning", 3200);
      } else {
        setStatus("QR code not accepted.", "error", 3600);
      }
    } catch (_) {
      if (window.SnapBoxSkeleton && typeof window.SnapBoxSkeleton.clear === "function") {
        window.SnapBoxSkeleton.clear(resultSlot);
      }
      showOfflineSingleCaptureForm(rawPayload, mode);
      setStatus("Weak signal / timeout — scan ready to queue offline.", "warning", 3600);
    } finally {
      if (window.SnapBoxSkeleton && typeof window.SnapBoxSkeleton.clear === "function") {
        window.SnapBoxSkeleton.clear(resultSlot);
      }
      inFlightScan = false;
      // Release camera hardware while the user reviews or fills the single-scan card.
      if (pausedForSingleReview && cameraStream) {
        teardownCamera();
        isPaused = true;
        updatePauseUi();
        if (pauseBtn) pauseBtn.disabled = false;
        if (viewfinder) viewfinder.dataset.cameraState = "paused";
      }
    }
  }

  async function submitSingleActionForm(form) {
    if (!resultSlot) return;
    if (isReadOnly()) {
      showRejectionCard(
        "View Only",
        "Admin mode is read-only. You can look up assets but not change them."
      );
      setStatus("Admin mode is read-only.", "warning", 3000);
      return;
    }
    const submitBtn = form.querySelector('button[type="submit"]');
    if (submitBtn) submitBtn.disabled = true;

    const idemKey = form.dataset.pendingIdemKey || generateUuid();
    form.dataset.pendingIdemKey = idemKey;

    const formData = new FormData(form);
    const jsonPayload = {};
    formData.forEach((value, key) => {
      jsonPayload[key] = value;
    });
    const mode = jsonPayload.mode || currentMode();
    const rawPayload = jsonPayload.raw_payload || lastDecodedPayload || "";
    const parsedCode = parseDisplayCode(rawPayload);
    const expectedVersion = jsonPayload.expected_version
      ? Number(jsonPayload.expected_version)
      : null;

    const queueSingleOffline = async (reason) => {
      const q = offlineQueue();
      if (!q) {
        setStatus("Network error while submitting. Tap confirm again to safely retry.", "error");
        if (submitBtn) submitBtn.disabled = false;
        return;
      }
      await q.enqueue({
        idempotency_key: idemKey,
        kind: "single",
        mode,
        url: form.dataset.actionUrl || ACTION_URL,
        raw_payload: rawPayload,
        parsed_code: parsedCode,
        expected_version: Number.isFinite(expectedVersion) ? expectedVersion : null,
        payload: jsonPayload,
        summary: `${mode} · ${parsedCode}`,
      });
      showQueuedOfflineCard(mode, parsedCode, idemKey, reason);
      setStatus("Queued offline — Pending sync.", "warning", 3600);
    };

    if (form.dataset.offlineCapture === "1" || navigator.onLine === false) {
      await queueSingleOffline();
      return;
    }

    const payload = new URLSearchParams(formData);
    const url = form.dataset.actionUrl || ACTION_URL;
    setStatus("Submitting action...", "info");

    try {
      const response = await timedFetch(url, {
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

      const hxRedirect = response.headers.get("HX-Redirect");
      if (hxRedirect || response.status === 204 || response.redirected) {
        const dest = hxRedirect || (response.redirected ? response.url : "") || "/accounts/login/";
        setStatus("Session expired — redirecting to sign in...", "warning");
        teardownCamera();
        window.location.assign(dest);
        return;
      }

      if (response.status >= 500) {
        await queueSingleOffline(
          `Server temporarily unavailable (${response.status}). Saved locally with key ${idemKey.slice(0, 8)}… for safe replay.`
        );
        return;
      }

      const html = await response.text();
      if (window.SnapBoxSkeleton && typeof window.SnapBoxSkeleton.clear === "function") {
        window.SnapBoxSkeleton.clear(resultSlot);
      }
      resultSlot.innerHTML = html;
      if (window.htmx && typeof window.htmx.process === "function") {
        window.htmx.process(resultSlot);
      }

      if (response.ok) {
        const replayed = response.headers.get("X-Idempotent-Replay") === "true";
        setStatus(
          replayed
            ? "Action already recorded — refreshing page..."
            : "Action recorded — refreshing page...",
          "success"
        );
        window.dispatchEvent(
          new CustomEvent("snapbox:data-mutated", {
            detail: { tags: ["custody", "assets", "lookup", "home", "menu"], refreshActive: false },
          })
        );
        teardownCamera();
        window.setTimeout(() => window.location.reload(), 650);
      } else if (response.status === 409) {
        setStatus("Conflict detected — review details below.", "warning");
      } else if (response.status === 403) {
        setStatus("QR code not accepted — security or role check failed.", "error");
      } else {
        setStatus("Action could not be completed.", "error");
      }
    } catch (_) {
      await queueSingleOffline();
    }
  }

  function resumeSingleScanning() {
    pausedForSingleReview = false;
    recentScans.clear();
    if (resultSlot) resultSlot.innerHTML = "";
    if (!isPaused && isOpen && !cameraStream) {
      startCamera(selectedDeviceId);
      return;
    }
    if (!isPaused && cameraStream && viewfinder) {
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
      encodeFields: batchSlot.querySelector("#scanner-batch-encode-fields"),
      encodeNameInput: batchSlot.querySelector("#scanner-batch-name"),
      encodeModelInput: batchSlot.querySelector("#scanner-batch-model"),
      encodeCategorySelect: batchSlot.querySelector("#scanner-batch-category"),
      encodeLocationInput: batchSlot.querySelector("#scanner-batch-encode-location"),
      holderField: batchSlot.querySelector("#scanner-batch-holder-field"),
      holderSelect: batchSlot.querySelector("#scanner-batch-holder"),
      conditionField: batchSlot.querySelector("#scanner-batch-condition-field"),
      conditionSelect: batchSlot.querySelector("#scanner-batch-condition"),
      verifyFields: batchSlot.querySelector("#scanner-batch-verify-fields"),
      auditStatusSelect: batchSlot.querySelector("#scanner-batch-audit-status"),
      locationInput: batchSlot.querySelector("#scanner-batch-location"),
    };
  }

  function syncBatchParamVisibility() {
    const mode = currentMode();
    const els = getBatchElements();
    if (els.encodeFields) els.encodeFields.hidden = mode !== "encode";
    if (els.holderField) els.holderField.hidden = mode !== "check-out";
    if (els.conditionField) els.conditionField.hidden = mode !== "check-in";
    if (els.verifyFields) els.verifyFields.hidden = mode !== "verify";
    if (workflow === "batch") {
      if (mode === "check-out" && els.holderSelect) {
        loadHoldersInto(els.holderSelect);
      }
      if (mode === "encode" && els.encodeCategorySelect) {
        loadEncodeCategoriesInto(els.encodeCategorySelect);
      }
      if (mode === "encode" && els.encodeLocationInput) {
        loadBatchLocationsInto(els.encodeLocationInput, "No location");
      }
      if (mode === "verify" && els.locationInput) {
        loadBatchLocationsInto(els.locationInput, "Keep current location");
      }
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
      submitBtn.textContent =
        currentMode() === "encode"
          ? "Create & link (" + count + ")"
          : "Submit batch (" + count + ")";
    }
    if (!listEl) return;

    listEl.innerHTML = "";
    if (count === 0) {
      const empty = document.createElement("li");
      empty.className = "scanner-batch__empty";
      empty.textContent =
        currentMode() === "encode"
          ? "Scan multiple unlinked signed QR labels to create similar assets in one batch."
          : "Scan signed QR labels in Encode, Check in, Check out, or Verify mode to build a batch.";
      listEl.appendChild(empty);
      return;
    }

    batchQueue.forEach((item) => {
      const li = document.createElement("li");
      li.className = "scanner-batch__item" + (item.conflictMessage ? " scanner-batch__item--conflict" : "");

      const info = document.createElement("div");
      info.className = "scanner-batch__item-info";

      const codeEl = document.createElement("strong");
      codeEl.textContent = item.is_unlinked
        ? item.unit_number + " · Unlinked QR"
        : item.unit_number + " · v" + item.version;
      info.appendChild(codeEl);

      const meta = document.createElement("span");
      meta.className = "scanner-batch__item-meta";
      if (item.offline_unverified) {
        meta.textContent = "Queued offline · Pending server verification";
      } else {
        meta.textContent = item.is_unlinked
          ? "Ready to create new asset · Verified QR"
          : item.name + " · " + item.status_display + " · Verified QR";
      }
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

  function addOfflineBatchItem(rawPayload, mode) {
    const code = parseDisplayCode(rawPayload);
    if (!code) return;
    if (batchQueue.has(code)) {
      setStatus(code + " is already in the offline batch queue.", "warning", 2200);
      return;
    }
    if (resultSlot) resultSlot.innerHTML = "";
    batchQueue.set(code, {
      raw_payload: rawPayload,
      unit_number: code,
      name: mode === "encode" ? "New asset" : "Pending lookup",
      version: null,
      status_display: "Pending sync",
      is_unlinked: mode === "encode",
      offline_unverified: true,
      conflictMessage: "",
    });
    pendingBatchIdemKey = null;
    renderBatchQueue();
    setStatus("Queued " + code + " offline — pending server check on sync.", "warning", 2600);
  }

  async function resolveForBatch(rawPayload, inputSource) {
    const mode = currentMode();
    if (!BATCH_MODES.has(mode)) {
      const msg = "Switch to Encode, Check in, Check out, or Verify mode for batch scanning.";
      setStatus(msg, "warning", 3200);
      showRejectionCard("Batch Mode Required", msg);
      return;
    }

    if (navigator.onLine === false) {
      addOfflineBatchItem(rawPayload, mode);
      return;
    }

    inFlightScan = true;
    setStatus("QR detected — validating...", "info");
    try {
      const response = await timedFetch(RESOLVE_URL, {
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
          input_source: inputSource || lastInputSource || "qr",
        }),
        credentials: "same-origin",
      });
      const batchResolveCt = (response.headers.get("Content-Type") || "").toLowerCase();
      if (
        response.headers.get("HX-Redirect") ||
        response.status === 204 ||
        response.redirected ||
        !batchResolveCt.includes("application/json")
      ) {
        const dest =
          response.headers.get("HX-Redirect") ||
          (response.redirected ? response.url : "") ||
          "/accounts/login/";
        setStatus("Session expired — redirecting to sign in...", "warning");
        teardownCamera();
        window.location.assign(dest);
        return;
      }
      const data = await response.json();

      if (!response.ok) {
        const errMsg = data.message || "QR code not accepted.";
        setStatus(errMsg, response.status === 404 ? "warning" : "error", 3800);
        showRejectionCard(
          response.status === 403 ? "QR Not Accepted (403)" : "QR Not Accepted",
          errMsg,
          data.scanned_code || data.unit_number || ""
        );
        return;
      }

      if (mode === "encode") {
        if (data.resolution_state !== "unlinked") {
          const msg =
            (data.asset ? data.asset.unit_number : "This label") +
            " is already linked. Switch to Single mode to edit it.";
          setStatus(msg, "warning", 3200);
          showRejectionCard("Already Linked", msg, data.asset ? data.asset.unit_number : "");
          return;
        }
        const labelCode = data.label_code;
        if (batchQueue.has(labelCode)) {
          setStatus(labelCode + " is already in the batch queue.", "warning", 2200);
          return;
        }
        if (resultSlot) resultSlot.innerHTML = "";
        batchQueue.set(labelCode, {
          raw_payload: rawPayload,
          unit_number: labelCode,
          name: "New asset",
          version: null,
          status_display: "Unlinked",
          is_unlinked: true,
          conflictMessage: "",
        });
        pendingBatchIdemKey = null;
        renderBatchQueue();
        setStatus("Queued unlinked label " + labelCode + " for batch creation.", "success", 2000);
        return;
      }

      if (data.resolution_state === "unlinked") {
        const msg = data.message || "Label is unlinked. Encode it first.";
        setStatus(msg, "warning", 3400);
        showRejectionCard("Unlinked Label", msg, data.label_code || "");
        return;
      }
      if (data.custody_mismatch) {
        const msg = data.mismatch_message || "Custody state mismatch.";
        setStatus(msg, "warning", 3600);
        showRejectionCard("Custody Mismatch", msg, data.asset ? data.asset.unit_number : "");
        return;
      }

      const asset = data.asset;
      if (!asset || !asset.unit_number) return;

      if (batchQueue.has(asset.unit_number)) {
        setStatus(asset.unit_number + " is already in the batch queue.", "warning", 2200);
        return;
      }

      if (resultSlot) resultSlot.innerHTML = "";
      batchQueue.set(asset.unit_number, {
        raw_payload: rawPayload,
        unit_number: asset.unit_number,
        name: asset.name,
        version: asset.version,
        status_display: asset.status_display,
        is_unlinked: false,
        conflictMessage: "",
      });
      pendingBatchIdemKey = null;
      renderBatchQueue();
      setStatus("Added " + asset.unit_number + " (v" + asset.version + ") to batch.", "success", 2000);
    } catch (_) {
      addOfflineBatchItem(rawPayload, mode);
    } finally {
      inFlightScan = false;
    }
  }

  async function submitBatch() {
    if (isReadOnly()) {
      showRejectionCard(
        "View Only",
        "Admin mode is read-only. You can look up assets but not change them."
      );
      setStatus("Admin mode is read-only.", "warning", 3000);
      return;
    }
    if (batchQueue.size === 0) return;
    if (cameraStream) {
      releaseCameraAndPause("Camera paused while submitting batch. Tap Resume scan to scan more.");
    }
    const mode = currentMode();
    const els = getBatchElements();

    const payload = {
      mode,
      items: Array.from(batchQueue.values()).map((item) => {
        const entry = { raw_payload: item.raw_payload };
        if (item.version !== null && item.version !== undefined) {
          entry.expected_version = item.version;
        }
        return entry;
      }),
    };

    if (mode === "encode") {
      payload.encode_op = "create";
      if (els.encodeNameInput) payload.name = els.encodeNameInput.value.trim();
      if (els.encodeModelInput) payload.model = els.encodeModelInput.value.trim();
      if (els.encodeCategorySelect) payload.category_id = els.encodeCategorySelect.value;
      if (els.encodeLocationInput) payload.location = els.encodeLocationInput.value.trim();
    } else if (mode === "check-out") {
      if (els.holderSelect) payload.holder_id = els.holderSelect.value;
    } else if (mode === "check-in") {
      if (els.conditionSelect) payload.return_condition = els.conditionSelect.value;
    } else if (mode === "verify") {
      if (els.auditStatusSelect) payload.audit_status = els.auditStatusSelect.value;
      if (els.locationInput) payload.location = els.locationInput.value.trim();
    }

    const idemKey = pendingBatchIdemKey || generateUuid();
    pendingBatchIdemKey = idemKey;

    const queueBatchOffline = async (reason) => {
      const q = offlineQueue();
      if (!q) {
        setStatus("Network error while submitting batch. Tap Submit again to safely retry.", "error");
        return;
      }
      const count = batchQueue.size;
      await q.enqueue({
        idempotency_key: idemKey,
        kind: "batch",
        mode,
        url: BATCH_URL,
        raw_payload: "",
        parsed_code: `${count} items`,
        expected_version: null,
        payload,
        summary: `Batch ${mode} (${count} item${count === 1 ? "" : "s"})`,
      });
      batchQueue.clear();
      pendingBatchIdemKey = null;
      renderBatchQueue();
      showQueuedOfflineCard(mode, `${count} items`, idemKey, reason);
      setStatus("Batch queued offline — Pending sync.", "warning", 3600);
    };

    if (navigator.onLine === false) {
      await queueBatchOffline();
      return;
    }

    if (els.submitBtn) els.submitBtn.disabled = true;
    setStatus("Submitting batch (" + batchQueue.size + ")...", "info");

    try {
      const response = await timedFetch(BATCH_URL, {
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
      if (response.status >= 500) {
        await queueBatchOffline(
          `Server temporarily unavailable (${response.status}). Batch saved locally (key ${idemKey.slice(0, 8)}…) for safe replay.`
        );
        return;
      }
      const batchSubmitCt = (response.headers.get("Content-Type") || "").toLowerCase();
      if (
        response.headers.get("HX-Redirect") ||
        response.status === 204 ||
        response.redirected ||
        !batchSubmitCt.includes("application/json")
      ) {
        const dest =
          response.headers.get("HX-Redirect") ||
          (response.redirected ? response.url : "") ||
          "/accounts/login/";
        setStatus("Session expired — redirecting to sign in...", "warning");
        teardownCamera();
        window.location.assign(dest);
        return;
      }
      const data = await response.json();

      if (response.ok) {
        const replayed = response.headers.get("X-Idempotent-Replay") === "true";
        batchQueue.clear();
        pendingBatchIdemKey = null;
        if (resultSlot) resultSlot.innerHTML = "";
        renderBatchQueue();
        setStatus(
          (data.message || "Batch completed.") +
            (replayed ? " (Replayed)" : "") +
            " Refreshing page...",
          "success"
        );
        window.dispatchEvent(
          new CustomEvent("snapbox:data-mutated", {
            detail: { tags: ["custody", "assets", "lookup", "home", "menu"], refreshActive: false },
          })
        );
        teardownCamera();
        window.setTimeout(() => window.location.reload(), 650);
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
            item.conflictMessage = conflict.message || "Conflict — remove or resolve.";
          }
        });
        renderBatchQueue();
        setStatus(data.message || "Conflict detected. Review queue and retry.", "warning");
        return;
      }

      pendingBatchIdemKey = null;
      const errMsg = data.message || "Batch submission blocked.";
      setStatus(errMsg, "error");
      showRejectionCard("Batch Blocked", errMsg);
    } catch (_) {
      await queueBatchOffline();
    } finally {
      if (els.submitBtn) els.submitBtn.disabled = batchQueue.size === 0;
    }
  }

  /* ---------- Persistent Offline Queue Rendering ---------- */

  function renderOfflineQueue(items) {
    const section = batchSlot && batchSlot.querySelector("#scanner-offline-queue");
    const countEl = batchSlot && batchSlot.querySelector("#scanner-offline-count");
    const listEl = batchSlot && batchSlot.querySelector("#scanner-offline-list");
    const syncBtn = batchSlot && batchSlot.querySelector("#scanner-offline-sync-btn");
    if (!section || !listEl) return;

    const rows = Array.isArray(items) ? items : [];
    section.hidden = rows.length === 0;
    if (countEl) {
      const pending = rows.filter((i) => i.status === "pending").length;
      const conflicts = rows.filter((i) => i.status === "conflict").length;
      const rejected = rows.filter((i) => i.status === "rejected").length;
      const parts = [];
      if (pending) parts.push(`${pending} pending sync`);
      if (conflicts) parts.push(`${conflicts} conflict (409)`);
      if (rejected) parts.push(`${rejected} rejected`);
      countEl.textContent = parts.join(" · ") || "0 items waiting to sync";
    }
    if (syncBtn) {
      syncBtn.disabled =
        navigator.onLine === false || !rows.some((i) => i.status === "pending");
    }

    listEl.innerHTML = "";
    rows.forEach((item) => {
      const li = document.createElement("li");
      li.className =
        "scanner-offline-item" +
        (item.status === "conflict"
          ? " scanner-offline-item--conflict"
          : item.status === "rejected"
          ? " scanner-offline-item--rejected"
          : "");

      const head = document.createElement("div");
      head.className = "scanner-offline-item__head";

      const title = document.createElement("strong");
      title.textContent = item.summary || `${item.mode} · ${item.parsed_code}`;
      head.appendChild(title);

      const badge = document.createElement("span");
      if (item.status === "conflict") {
        badge.className = "scanner-badge scanner-badge--conflict";
        badge.textContent = "Conflict (409)";
      } else if (item.status === "rejected") {
        badge.className = "scanner-badge scanner-badge--error";
        badge.textContent = `Rejected (${item.status_code || 400})`;
      } else {
        badge.className = "scanner-badge scanner-badge--pending";
        badge.textContent = "Pending sync";
      }
      head.appendChild(badge);
      li.appendChild(head);

      const meta = document.createElement("p");
      meta.className = "scanner-offline-item__meta";
      const timeLabel = item.created_at
        ? new Date(item.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
        : "";
      meta.textContent = `Mode: ${item.mode} · Key: ${String(item.idempotency_key || "").slice(0, 8)}…${timeLabel ? " · " + timeLabel : ""}`;
      li.appendChild(meta);

      if (item.error_message) {
        const err = document.createElement("p");
        err.className = "scanner-offline-item__error";
        err.textContent = item.error_message;
        li.appendChild(err);
      }

      const actions = document.createElement("div");
      actions.className = "scanner-offline-item__actions";
      if (item.status === "conflict") {
        const details = item.conflict_details || {};
        const retryBtnEl = document.createElement("button");
        retryBtnEl.type = "button";
        retryBtnEl.className = "scanner-action-btn scanner-action-btn--primary";
        retryBtnEl.dataset.offlineResolve = item.idempotency_key;
        retryBtnEl.textContent = details.current_version
          ? `Use v${details.current_version} & retry`
          : "Review & retry";
        actions.appendChild(retryBtnEl);
      }
      const removeBtnEl = document.createElement("button");
      removeBtnEl.type = "button";
      removeBtnEl.className = "scanner-batch__remove";
      removeBtnEl.dataset.offlineRemove = item.idempotency_key;
      removeBtnEl.textContent = item.status === "rejected" ? "Dismiss" : "Discard";
      actions.appendChild(removeBtnEl);
      li.appendChild(actions);

      listEl.appendChild(li);
    });
  }

  window.addEventListener("snapbox:queue-changed", (event) => {
    renderOfflineQueue(event && event.detail ? event.detail.items : []);
  });

  /* ---------- Workflow & Mode Sync ---------- */

  function setWorkflow(nextWorkflow) {
    const readOnly = isReadOnly();
    workflow = !readOnly && nextWorkflow === "batch" ? "batch" : "single";
    overlay.dataset.scanWorkflow = workflow;

    if (workflowToggle) {
      workflowToggle.hidden = readOnly;
      workflowToggle.querySelectorAll("[data-workflow-option]").forEach((btn) => {
        const active = btn.dataset.workflowOption === workflow;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-pressed", String(active));
      });
    }

    if (batchSlot) {
      batchSlot.hidden = readOnly;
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
      if (!isPaused && cameraStream && viewfinder) {
        viewfinder.dataset.cameraState = "live";
      }
    } else {
      setStatus("", "info");
    }
  }

  function handleOverlayOpened(requestedWorkflow) {
    if (isOpen) return;
    isOpen = true;
    isPaused = false;
    pausedForSingleReview = false;
    recentScans.clear();
    if (resultSlot) resultSlot.innerHTML = "";
    setWorkflow(requestedWorkflow || overlay.dataset.scanWorkflow || "single");
    updatePauseUi();
    const q = offlineQueue();
    if (q && typeof q.refresh === "function") {
      q.refresh();
    }
    startCamera();
  }

  function handleOverlayClosed() {
    if (!isOpen && !cameraStream) return;
    isOpen = false;
    isPaused = false;
    pausedForSingleReview = false;
    teardownCamera();
    setStatus("", "info");
  }

  /* ---------- Event Wiring ---------- */

  overlay.addEventListener("snapbox:scanner:open", function (event) {
    handleOverlayOpened(event.detail && event.detail.workflow);
  });

  overlay.addEventListener("snapbox:scanner:close", function () {
    handleOverlayClosed();
  });

  // Belt-and-suspenders observer: ensures scanner boots even if overlay is opened without CustomEvent.
  if (typeof MutationObserver === "function") {
    const observer = new MutationObserver(() => {
      if (!overlay.hidden && overlay.getAttribute("aria-hidden") === "false" && !isOpen) {
        handleOverlayOpened(overlay.dataset.scanWorkflow);
      } else if ((overlay.hidden || overlay.getAttribute("aria-hidden") === "true") && isOpen) {
        handleOverlayClosed();
      }
    });
    observer.observe(overlay, { attributes: true, attributeFilter: ["hidden", "aria-hidden"] });
  }

  overlay.addEventListener("snapbox:scanner:modechange", function () {
    if (workflow === "batch") {
      batchQueue.clear();
      pendingBatchIdemKey = null;
      syncBatchParamVisibility();
      renderBatchQueue();
      if (!BATCH_MODES.has(currentMode())) {
        setStatus("Batch commit applies to Encode, Check in, Check out, and Verify modes.", "warning", 2800);
      }
    } else if (pausedForSingleReview && lastDecodedPayload) {
      resolveForSingle(lastDecodedPayload, lastInputSource);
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
    pauseBtn.addEventListener("click", togglePause);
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
      lastInputSource = "manual";
      if (workflow === "batch") {
        resolveForBatch(value, "manual");
      } else {
        resolveForSingle(value, "manual");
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

    const encodeTabBtn = target.closest("[data-encode-tab]");
    if (encodeTabBtn && resultSlot) {
      const chosen = encodeTabBtn.dataset.encodeTab;
      resultSlot.querySelectorAll("[data-encode-tab]").forEach((btn) => {
        const active = btn.dataset.encodeTab === chosen;
        btn.classList.toggle("scanner-action-btn--primary", active);
        btn.setAttribute("aria-selected", String(active));
      });
      resultSlot.querySelectorAll("[data-encode-panel]").forEach((panel) => {
        panel.hidden = panel.dataset.encodePanel !== chosen;
      });
      return;
    }

    const switchModeBtn = target.closest("[data-scanner-switch-mode]");
    if (switchModeBtn) {
      const nextMode = switchModeBtn.dataset.scannerSwitchMode;
      pausedForSingleReview = true;
      overlay.dispatchEvent(new CustomEvent("snapbox:scanner:set-mode", { detail: { mode: nextMode } }));
      return;
    }

    const reloadRetryBtn = target.closest("[data-scanner-reload-retry]");
    if (reloadRetryBtn && lastDecodedPayload) {
      resolveForSingle(lastDecodedPayload, lastInputSource);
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

    if (target.closest("#scanner-batch-review-pause")) {
      releaseCameraAndPause("Camera paused for batch review. Tap Resume scan to scan more.");
      return;
    }

    if (target.closest("#scanner-batch-submit")) {
      submitBatch();
      return;
    }

    if (target.closest("#scanner-offline-sync-btn, [data-offline-sync-now]")) {
      const q = offlineQueue();
      if (q) {
        setStatus("Syncing queued actions...", "info");
        q.replayAll({ force: true }).then((result) => {
          if (result.authRequired) {
            setStatus("Sign in required before queued scans can sync.", "warning", 4000);
          } else if (result.conflicts > 0) {
            setStatus(`${result.conflicts} conflict(s) (409) need manual review below.`, "warning", 4000);
          } else if (result.rejected > 0) {
            setStatus(`${result.rejected} queued item(s) rejected by server checks.`, "error", 4000);
          } else if (result.synced > 0) {
            setStatus(`Synced ${result.synced} queued action(s). Refreshing...`, "success");
            window.setTimeout(() => window.location.reload(), 650);
          }
        });
      }
      return;
    }

    const offlineResolveBtn = target.closest("[data-offline-resolve]");
    if (offlineResolveBtn) {
      const q = offlineQueue();
      if (q) {
        q.resolveConflictAndRetry(offlineResolveBtn.dataset.offlineResolve);
      }
      return;
    }

    const offlineRemoveBtn = target.closest("[data-offline-remove]");
    if (offlineRemoveBtn) {
      const q = offlineQueue();
      if (q) {
        q.remove(offlineRemoveBtn.dataset.offlineRemove);
      }
    }
  });

  overlay.addEventListener("input", function (event) {
    const searchInput = event.target.closest("[data-link-asset-search]");
    if (!searchInput || !resultSlot) return;
    const form = searchInput.closest("form");
    const selectEl = form && form.querySelector("[data-link-asset-select]");
    const versionInput = form && form.querySelector("[data-link-expected-version]");
    window.clearTimeout(linkSearchTimer);
    linkSearchTimer = window.setTimeout(() => {
      refreshLinkableAssetOptions(searchInput.value.trim(), selectEl, versionInput);
    }, 180);
  });

  overlay.addEventListener("change", function (event) {
    const linkSelect = event.target.closest("[data-link-asset-select]");
    if (!linkSelect) return;
    const form = linkSelect.closest("form");
    const versionInput = form && form.querySelector("[data-link-expected-version]");
    syncSelectedLinkVersion(linkSelect, versionInput);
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
    } else if (!isPaused && !pausedForSingleReview) {
      startCamera(selectedDeviceId);
    }
  });

  window.addEventListener("pagehide", teardownCamera);

  overlay.addEventListener("focusin", function (event) {
    if (!isOpen || isPaused || !cameraStream) return;
    if (event.target && event.target.closest && event.target.closest("#scanner-batch-params")) {
      releaseCameraAndPause("Camera paused for batch review. Tap Resume scan to scan more.");
    }
  });

  window.addEventListener("snapbox:modal:open", function () {
    if (!isOpen || !cameraStream) return;
    releaseCameraAndPause("Camera paused while another modal is open. Tap Resume scan to continue.");
  });

  window.addEventListener("snapbox:scanner:pause", function () {
    if (!isOpen) return;
    releaseCameraAndPause();
  });

  document.body.addEventListener("htmx:beforeSwap", function (event) {
    if (!isOpen) return;
    const swapTarget = event.detail && event.detail.target;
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
