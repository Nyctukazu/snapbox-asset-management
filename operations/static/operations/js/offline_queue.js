/**
 * Operations Offline Scan & Action Queue (IndexedDB with localStorage fallback).
 *
 * Persists single/batch scan writes when offline or on timeout, storing the raw
 * signed QR payload verbatim with a stable Idempotency-Key. Contains zero domain
 * business logic — server-side HMAC verification, RBAC, OCC 409 conflict checks,
 * and hash-chained ActivityLog writes run authoritatively on replay.
 */
(function () {
  "use strict";

  const DB_NAME = "snapbox_offline_ops_v1";
  const STORE_NAME = "scan_queue";
  const FALLBACK_KEY = "snapbox_offline_queue_fallback_v1";
  const DEFAULT_TIMEOUT_MS = 8000;
  const BASE_BACKOFF_MS = 2000;
  const MAX_BACKOFF_MS = 60000;

  let dbPromise = null;
  let isSyncing = false;
  let backoffTimer = null;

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
        // Ignore malformed JSON
      }
    }
    return "";
  }

  function parseDisplayCode(rawPayload) {
    const text = String(rawPayload || "").trim();
    if (!text) return "";

    const signedMatch = text.match(/^SBX1:[AB]:([A-Z0-9._-]+):[0-9A-F]+$/i);
    if (signedMatch) return signedMatch[1].toUpperCase();

    const legacyMatch = text.match(/^SBX1[:|]([A-Z0-9._-]+)[:|][0-9A-F]+$/i);
    if (legacyMatch) return legacyMatch[1].toUpperCase();

    if (text.startsWith("{") && text.endsWith("}")) {
      try {
        const parsed = JSON.parse(text);
        if (parsed && typeof parsed === "object") {
          const candidate = parsed.c || parsed.code || parsed.unit_number || parsed.id;
          if (candidate) return String(candidate).trim().toUpperCase().slice(0, 40);
        }
      } catch (_) {
        // Ignore invalid JSON payload
      }
    }

    if (/^https?:\/\//i.test(text) || text.startsWith("/")) {
      try {
        const url = new URL(text, window.location.origin);
        const paramCode = url.searchParams.get("code") || url.searchParams.get("q");
        if (paramCode) return paramCode.trim().toUpperCase().slice(0, 40);
        const pathMatch = url.pathname.match(/\/asset\/([^/]+)\//i);
        if (pathMatch) return decodeURIComponent(pathMatch[1]).trim().toUpperCase().slice(0, 40);
      } catch (_) {
        // Ignore malformed URL
      }
    }

    return text.toUpperCase().slice(0, 40);
  }

  /* ---------- Storage Layer (IndexedDB + localStorage fallback) ---------- */

  function openDb() {
    if (dbPromise) return dbPromise;
    if (!("indexedDB" in window)) {
      return Promise.resolve(null);
    }
    dbPromise = new Promise((resolve) => {
      try {
        const req = window.indexedDB.open(DB_NAME, 1);
        req.onupgradeneeded = () => {
          const db = req.result;
          if (!db.objectStoreNames.contains(STORE_NAME)) {
            db.createObjectStore(STORE_NAME, { keyPath: "idempotency_key" });
          }
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => resolve(null);
        req.onblocked = () => resolve(null);
      } catch (_) {
        resolve(null);
      }
    });
    return dbPromise;
  }

  function readFallback() {
    try {
      const raw = window.localStorage.getItem(FALLBACK_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch (_) {
      return [];
    }
  }

  function writeFallback(items) {
    try {
      window.localStorage.setItem(FALLBACK_KEY, JSON.stringify(items));
    } catch (_) {
      // Ignore quota errors
    }
  }

  async function listItems() {
    const db = await openDb();
    let items;
    if (db) {
      items = await new Promise((resolve) => {
        try {
          const tx = db.transaction(STORE_NAME, "readonly");
          const store = tx.objectStore(STORE_NAME);
          const req = store.getAll();
          req.onsuccess = () => resolve(Array.isArray(req.result) ? req.result : []);
          req.onerror = () => resolve(readFallback());
        } catch (_) {
          resolve(readFallback());
        }
      });
    } else {
      items = readFallback();
    }
    return items.sort((a, b) => (a.created_at || 0) - (b.created_at || 0));
  }

  async function putItem(record) {
    const db = await openDb();
    if (db) {
      const ok = await new Promise((resolve) => {
        try {
          const tx = db.transaction(STORE_NAME, "readwrite");
          tx.objectStore(STORE_NAME).put(record);
          tx.oncomplete = () => resolve(true);
          tx.onerror = () => resolve(false);
        } catch (_) {
          resolve(false);
        }
      });
      if (ok) return record;
    }
    const items = readFallback().filter((item) => item.idempotency_key !== record.idempotency_key);
    items.push(record);
    writeFallback(items);
    return record;
  }

  async function deleteItem(idempotencyKey) {
    const db = await openDb();
    if (db) {
      await new Promise((resolve) => {
        try {
          const tx = db.transaction(STORE_NAME, "readwrite");
          tx.objectStore(STORE_NAME).delete(idempotencyKey);
          tx.oncomplete = () => resolve(true);
          tx.onerror = () => resolve(false);
        } catch (_) {
          resolve(false);
        }
      });
    }
    const items = readFallback().filter((item) => item.idempotency_key !== idempotencyKey);
    writeFallback(items);
  }

  async function notifyChange() {
    const items = await listItems();
    const pending = items.filter((item) => item.status === "pending").length;
    const conflicts = items.filter((item) => item.status === "conflict").length;
    const rejected = items.filter((item) => item.status === "rejected").length;
    window.dispatchEvent(
      new CustomEvent("snapbox:queue-changed", {
        detail: {
          items,
          pending,
          conflicts,
          rejected,
          total: items.length,
          syncing: isSyncing,
        },
      })
    );
    return items;
  }

  function fetchWithTimeout(url, options = {}, timeoutMs = DEFAULT_TIMEOUT_MS) {
    if (typeof AbortController === "undefined") {
      return fetch(url, options);
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), timeoutMs);
    return fetch(url, { ...options, signal: controller.signal })
      .catch((error) => {
        window.dispatchEvent(new CustomEvent("snapbox:network-degraded"));
        throw error;
      })
      .finally(() => {
        window.clearTimeout(timer);
      });
  }

  async function enqueue(entry) {
    const idemKey = entry.idempotency_key || generateUuid();
    const rawPayload = entry.raw_payload || (entry.payload && entry.payload.raw_payload) || "";
    const parsedCode = entry.parsed_code || parseDisplayCode(rawPayload);
    const record = {
      idempotency_key: idemKey,
      kind: entry.kind === "batch" ? "batch" : "single",
      mode: entry.mode || (entry.payload && entry.payload.mode) || "verify",
      url:
        entry.url ||
        (entry.kind === "batch" ? "/operations/scanner/batch/" : "/operations/scanner/action/"),
      raw_payload: rawPayload,
      parsed_code: parsedCode,
      expected_version:
        entry.expected_version !== undefined ? entry.expected_version : null,
      payload: entry.payload || {},
      summary: entry.summary || parsedCode || "Queued scan",
      status: "pending",
      status_code: null,
      error_code: "",
      error_message: "",
      conflict_details: null,
      attempts: 0,
      next_retry_at: 0,
      created_at: Date.now(),
    };
    await putItem(record);
    await notifyChange();
    return record;
  }

  async function remove(idempotencyKey) {
    await deleteItem(idempotencyKey);
    await notifyChange();
  }

  function scheduleBackoff(items) {
    if (backoffTimer) {
      window.clearTimeout(backoffTimer);
      backoffTimer = null;
    }
    if (navigator.onLine === false) return;
    const now = Date.now();
    const pending = items.filter(
      (item) => item.status === "pending" && item.error_code !== "auth_required"
    );
    if (!pending.length) return;
    const soonest = Math.min(...pending.map((item) => item.next_retry_at || 0));
    const waitMs = Math.max(2000, soonest - now);
    backoffTimer = window.setTimeout(() => {
      replayAll({ force: false });
    }, Math.min(waitMs, MAX_BACKOFF_MS));
  }

  async function replayAll({ force = false } = {}) {
    if (isSyncing || navigator.onLine === false) {
      return { synced: 0, conflicts: 0, rejected: 0, remaining: 0, authRequired: false };
    }
    const items = await listItems();
    const pending = items.filter(
      (item) => item.status === "pending" && item.error_code !== "auth_required"
    );
    if (!pending.length) {
      return { synced: 0, conflicts: 0, rejected: 0, remaining: 0, authRequired: false };
    }

    isSyncing = true;
    await notifyChange();

    let synced = 0;
    let conflicts = 0;
    let rejected = 0;
    let authRequired = false;

    try {
      for (const item of pending) {
        if (!force && item.error_code === "auth_required") {
          continue;
        }
        if (!force && item.next_retry_at && item.next_retry_at > Date.now()) {
          continue;
        }
        if (force && item.error_code === "auth_required") {
          await putItem({ ...item, error_code: "", error_message: "" });
        }
        try {
          const response = await fetchWithTimeout(
            item.url,
            {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
                Accept: "application/json",
                "Idempotency-Key": item.idempotency_key,
                "X-CSRFToken": getCsrfToken(),
              },
              body: JSON.stringify(item.payload),
              credentials: "same-origin",
            },
            DEFAULT_TIMEOUT_MS
          );

          const contentType = (response.headers.get("Content-Type") || "").toLowerCase();
          if (response.redirected || !contentType.includes("application/json")) {
            authRequired = true;
            await putItem({
              ...item,
              error_code: "auth_required",
              error_message: "Sign in required to sync queued scans.",
            });
            break;
          }

          let data = {};
          try {
            data = await response.json();
          } catch (_) {
            data = {};
          }

          if (response.ok) {
            await deleteItem(item.idempotency_key);
            synced += 1;
            continue;
          }

          if (response.status === 409) {
            conflicts += 1;
            await putItem({
              ...item,
              status: "conflict",
              status_code: 409,
              error_code: data.error || "version_conflict",
              error_message:
                data.message ||
                "This record changed on the server. Review and retry manually.",
              conflict_details: {
                current_version: data.current_version || null,
                expected_version: data.expected_version || item.expected_version,
                asset: data.asset || null,
                conflicts: Array.isArray(data.conflicts) ? data.conflicts : [],
              },
            });
            continue;
          }

          if (response.status >= 400 && response.status < 500) {
            rejected += 1;
            await putItem({
              ...item,
              status: "rejected",
              status_code: response.status,
              error_code: data.error || "rejected",
              error_message:
                data.message ||
                `Rejected by server (${response.status}). Check QR signature and permissions.`,
            });
            continue;
          }

          // 5xx: retry with exponential backoff and preserve FIFO order.
          const attempts = (item.attempts || 0) + 1;
          const delay = Math.min(MAX_BACKOFF_MS, BASE_BACKOFF_MS * Math.pow(2, attempts - 1));
          await putItem({
            ...item,
            attempts,
            next_retry_at: Date.now() + delay,
            error_code: "server_error",
            error_message: "Server temporarily unavailable — will retry automatically.",
          });
          break;
        } catch (_) {
          const attempts = (item.attempts || 0) + 1;
          const delay = Math.min(MAX_BACKOFF_MS, BASE_BACKOFF_MS * Math.pow(2, attempts - 1));
          await putItem({
            ...item,
            attempts,
            next_retry_at: Date.now() + delay,
            error_code: "network_error",
            error_message: "Waiting for connection — will retry automatically.",
          });
          break;
        }
      }
    } finally {
      isSyncing = false;
    }

    const updated = await notifyChange();
    if (!authRequired) {
      scheduleBackoff(updated);
    }
    if (synced > 0) {
      window.dispatchEvent(
        new CustomEvent("snapbox:data-mutated", {
          detail: {
            tags: ["custody", "assets", "lookup", "home", "menu"],
            source: "offline-replay",
            refreshActive: true,
          },
        })
      );
    }
    return {
      synced,
      conflicts,
      rejected,
      remaining: updated.filter((item) => item.status === "pending").length,
      authRequired,
    };
  }

  async function resolveConflictAndRetry(idempotencyKey) {
    const items = await listItems();
    const existing = items.find((item) => item.idempotency_key === idempotencyKey);
    if (!existing) return null;

    const updatedPayload = { ...(existing.payload || {}) };
    const details = existing.conflict_details || {};
    let newExpectedVersion = existing.expected_version;

    if (existing.kind === "batch" && Array.isArray(updatedPayload.items)) {
      const versionMap = new Map();
      (details.conflicts || []).forEach((c) => {
        if (c && c.unit_number && c.current_version) {
          versionMap.set(String(c.unit_number).trim().toUpperCase(), c.current_version);
        }
      });
      updatedPayload.items = updatedPayload.items.map((entry) => {
        const code = parseDisplayCode(entry.raw_payload).toUpperCase();
        if (versionMap.has(code)) {
          return { ...entry, expected_version: versionMap.get(code) };
        }
        return entry;
      });
    } else if (details.current_version) {
      newExpectedVersion = details.current_version;
      updatedPayload.expected_version = details.current_version;
    }

    // Remove the stale record and enqueue with a fresh Idempotency-Key so the
    // server never rejects the updated payload as a key-mismatch 409.
    await deleteItem(idempotencyKey);
    await enqueue({
      idempotency_key: generateUuid(),
      kind: existing.kind,
      mode: existing.mode,
      url: existing.url,
      raw_payload: existing.raw_payload,
      parsed_code: existing.parsed_code,
      expected_version: newExpectedVersion,
      payload: updatedPayload,
      summary: existing.summary,
    });
    return replayAll({ force: true });
  }

  window.addEventListener("online", () => {
    replayAll({ force: true });
  });

  window.SnapBoxOfflineQueue = {
    enqueue,
    list: listItems,
    remove,
    replayAll,
    resolveConflictAndRetry,
    fetchWithTimeout,
    parseDisplayCode,
    refresh: notifyChange,
  };

  function initStartupReplay() {
    notifyChange().then((items) => {
      if (navigator.onLine !== false && items.some((i) => i.status === "pending")) {
        replayAll({ force: false });
      }
    });
  }

  // Emit initial queue state and auto-replay pending items once DOM is ready
  // (works both when loaded synchronously and with <script defer>).
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initStartupReplay);
  } else {
    initStartupReplay();
  }
})();
