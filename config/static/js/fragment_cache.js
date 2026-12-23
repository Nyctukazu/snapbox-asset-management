/* SnapBox · Client-Side Read-Fragment Cache (Memory + IndexedDB) with SWR & Mutation Invalidation
   Strictly scoped to non-admin read-only mobile HTMX fragments:
   - Allowlisted: /, /menu/, /menu/section/*, /operations/field/custody/, /operations/field/lookup/
   - NEVER caches Admin Mode, /integrity/alerts/, auth routes, /operations/scanner/,
     non-200 responses, HX-Redirect responses, or Cache-Control: no-store responses.
   - Deduplicates concurrent in-flight GETs per (targetId, url).
   - Evicts affected keys on scanner/check-in/check-out/encode/verify/edit/approval
     mutations or offline queue replay and refreshes only the active view's fragment. */
(function (root) {
  "use strict";

  const DB_NAME = "snapbox_fragment_cache_v1";
  const STORE_NAME = "fragments";
  const MAX_ENTRIES = 24;
  const FRESH_TTL_MS = 45 * 1000;
  const STALE_TTL_MS = 5 * 60 * 1000;

  const ALLOWED_PREFIXES = [
    "/menu/",
    "/operations/field/custody/",
    "/operations/field/lookup/",
  ];

  const DENIED_PREFIXES = [
    "/admin/",
    "/admin-mode/",
    "/accounts/",
    "/core/admin/",
    "/integrity/admin/",
    "/integrity/alerts/",
    "/operations/scanner/",
  ];

  function createFragmentCache(env) {
    const win = env.window || root;
    const doc = env.document || (win && win.document) || null;
    const fetchImpl = env.fetch || (win && win.fetch && win.fetch.bind(win)) || null;
    const nowFn = env.now || (() => Date.now());
    const idbFactory = env.indexedDB !== undefined ? env.indexedDB : win && win.indexedDB;
    const freshTtlMs = env.freshTtlMs || FRESH_TTL_MS;
    const staleTtlMs = env.staleTtlMs || STALE_TTL_MS;
    const origin = env.origin || (win && win.location && win.location.origin) || "http://localhost";

    const mem = new Map(); // cacheKey -> { key, targetId, url, html, ts, tags }
    const inflight = new Map(); // cacheKey -> Promise<{ ok, status, html, noStore, hxRedirect } | null>
    let dbPromise = null;

    function normalizeUrl(rawUrl) {
      const u = new URL(rawUrl, origin);
      u.hash = "";
      return u.pathname + u.search;
    }

    function isCacheableUrl(rawUrl) {
      if (doc && doc.documentElement && doc.documentElement.dataset.theme === "admin") {
        return false;
      }
      let u;
      try {
        u = new URL(rawUrl, origin);
      } catch (_) {
        return false;
      }
      if (u.origin !== origin) return false;
      if (u.searchParams.has("shell") || u.searchParams.get("append") === "1") return false;
      if (u.searchParams.get("export") === "csv") return false;
      const path = u.pathname;
      if (DENIED_PREFIXES.some((prefix) => path.startsWith(prefix))) {
        return false;
      }
      if (path === "/") return true;
      return ALLOWED_PREFIXES.some((prefix) => path.startsWith(prefix));
    }

    function tagsForUrl(rawUrl) {
      let path = "/";
      try {
        path = new URL(rawUrl, origin).pathname;
      } catch (_) {
        return ["home"];
      }
      if (path === "/") return ["home", "custody", "assets"];
      if (path.startsWith("/operations/field/custody/")) return ["custody", "assets"];
      if (path.startsWith("/operations/field/lookup/")) return ["lookup", "custody", "assets"];
      if (path.startsWith("/menu/")) return ["menu", "profile"];
      return ["home"];
    }

    function makeKey(targetId, rawUrl) {
      return `${targetId || "sb-page-content"}::${normalizeUrl(rawUrl)}`;
    }

    function openDb() {
      if (!idbFactory) return Promise.resolve(null);
      if (dbPromise) return dbPromise;
      dbPromise = new Promise((resolve) => {
        try {
          const req = idbFactory.open(DB_NAME, 1);
          req.onupgradeneeded = () => {
            const db = req.result;
            if (!db.objectStoreNames.contains(STORE_NAME)) {
              db.createObjectStore(STORE_NAME, { keyPath: "key" });
            }
          };
          req.onsuccess = () => resolve(req.result);
          req.onerror = () => resolve(null);
        } catch (_) {
          resolve(null);
        }
      });
      return dbPromise;
    }

    function idbPut(entry) {
      return openDb().then((db) => {
        if (!db) return;
        return new Promise((resolve) => {
          try {
            const tx = db.transaction(STORE_NAME, "readwrite");
            tx.objectStore(STORE_NAME).put(entry);
            tx.oncomplete = () => resolve();
            tx.onerror = () => resolve();
          } catch (_) {
            resolve();
          }
        });
      });
    }

    function idbDelete(keys) {
      if (!keys || !keys.length) return Promise.resolve();
      return openDb().then((db) => {
        if (!db) return;
        return new Promise((resolve) => {
          try {
            const tx = db.transaction(STORE_NAME, "readwrite");
            const store = tx.objectStore(STORE_NAME);
            keys.forEach((k) => store.delete(k));
            tx.oncomplete = () => resolve();
            tx.onerror = () => resolve();
          } catch (_) {
            resolve();
          }
        });
      });
    }

    function idbClear() {
      return openDb().then((db) => {
        if (!db) return;
        return new Promise((resolve) => {
          try {
            const tx = db.transaction(STORE_NAME, "readwrite");
            tx.objectStore(STORE_NAME).clear();
            tx.oncomplete = () => resolve();
            tx.onerror = () => resolve();
          } catch (_) {
            resolve();
          }
        });
      });
    }

    function hydrateFromIdb() {
      return openDb().then((db) => {
        if (!db) return 0;
        return new Promise((resolve) => {
          try {
            const tx = db.transaction(STORE_NAME, "readonly");
            const req = tx.objectStore(STORE_NAME).getAll();
            req.onsuccess = () => {
              const rows = Array.isArray(req.result) ? req.result : [];
              const now = nowFn();
              const expiredKeys = [];
              let hydrated = 0;
              rows.forEach((row) => {
                if (!row || !row.key || !row.url || !isCacheableUrl(row.url)) {
                  if (row && row.key) expiredKeys.push(row.key);
                  return;
                }
                if (now - Number(row.ts || 0) > staleTtlMs) {
                  expiredKeys.push(row.key);
                  return;
                }
                if (!mem.has(row.key)) {
                  mem.set(row.key, row);
                  hydrated += 1;
                }
              });
              if (expiredKeys.length) idbDelete(expiredKeys);
              resolve(hydrated);
            };
            req.onerror = () => resolve(0);
          } catch (_) {
            resolve(0);
          }
        });
      });
    }

    function put(targetId, rawUrl, html, headersLike) {
      if (typeof html !== "string" || !html) return false;
      if (!isCacheableUrl(rawUrl)) return false;

      if (headersLike && typeof headersLike.get === "function") {
        const cc = (headersLike.get("Cache-Control") || "").toLowerCase();
        if (cc.includes("no-store")) return false;
        if (headersLike.get("HX-Redirect")) return false;
      }

      const norm = normalizeUrl(rawUrl);
      const key = makeKey(targetId, norm);
      const entry = {
        key,
        targetId: targetId || "sb-page-content",
        url: norm,
        html,
        ts: nowFn(),
        tags: tagsForUrl(norm),
      };

      if (mem.has(key)) mem.delete(key);
      mem.set(key, entry);

      const evicted = [];
      while (mem.size > MAX_ENTRIES) {
        const oldestKey = mem.keys().next().value;
        mem.delete(oldestKey);
        evicted.push(oldestKey);
      }

      idbPut(entry);
      if (evicted.length) idbDelete(evicted);
      return true;
    }

    function get(targetId, rawUrl) {
      if (!isCacheableUrl(rawUrl)) {
        return { status: "miss", entry: null };
      }
      const key = makeKey(targetId, rawUrl);
      const entry = mem.get(key);
      if (!entry) {
        return { status: "miss", entry: null };
      }
      const age = nowFn() - entry.ts;
      if (age > staleTtlMs) {
        mem.delete(key);
        idbDelete([key]);
        return { status: "miss", entry: null };
      }
      // Refresh LRU order
      mem.delete(key);
      mem.set(key, entry);
      return {
        status: age <= freshTtlMs ? "fresh" : "stale",
        entry,
      };
    }

    function isInflight(targetId, rawUrl) {
      return inflight.has(makeKey(targetId, rawUrl));
    }

    function fetchFragment(targetId, rawUrl) {
      const norm = normalizeUrl(rawUrl);
      const key = makeKey(targetId, norm);
      if (inflight.has(key)) {
        return inflight.get(key);
      }
      if (!fetchImpl) {
        return Promise.resolve(null);
      }

      const promise = fetchImpl(norm, {
        method: "GET",
        credentials: "same-origin",
        headers: {
          "HX-Request": "true",
          "HX-Target": targetId || "sb-page-content",
          Accept: "text/html",
        },
      })
        .then(async (resp) => {
          const hxRedirect = resp.headers && resp.headers.get ? resp.headers.get("HX-Redirect") : "";
          const cc = (resp.headers && resp.headers.get ? resp.headers.get("Cache-Control") || "" : "").toLowerCase();
          const noStore = cc.includes("no-store");
          if (hxRedirect) {
            return { ok: false, status: resp.status, hxRedirect, html: "", noStore: true };
          }
          if (!resp.ok || resp.status !== 200) {
            return { ok: false, status: resp.status, hxRedirect: "", html: "", noStore: true };
          }
          const html = await resp.text();
          if (!noStore && isCacheableUrl(norm)) {
            put(targetId, norm, html, resp.headers);
          }
          return { ok: true, status: resp.status, hxRedirect: "", html, noStore };
        })
        .catch(() => null)
        .finally(() => {
          inflight.delete(key);
        });

      inflight.set(key, promise);
      return promise;
    }

    function invalidate(tagsOrAll, options) {
      const opts = options || {};
      const all = !tagsOrAll || tagsOrAll === "all" || tagsOrAll === "*";
      const tagSet = all ? null : new Set(Array.isArray(tagsOrAll) ? tagsOrAll : [tagsOrAll]);
      const removedKeys = [];

      for (const [key, entry] of mem.entries()) {
        if (all || (entry.tags && entry.tags.some((t) => tagSet.has(t)))) {
          mem.delete(key);
          removedKeys.push(key);
        }
      }

      if (all) {
        idbClear();
      } else if (removedKeys.length) {
        idbDelete(removedKeys);
      }

      if (typeof opts.onInvalidated === "function") {
        opts.onInvalidated({ removedKeys, all, tags: tagSet ? Array.from(tagSet) : ["*"] });
      }
      return removedKeys;
    }

    function clearAll() {
      mem.clear();
      inflight.clear();
      return idbClear();
    }

    return {
      FRESH_TTL_MS: freshTtlMs,
      STALE_TTL_MS: staleTtlMs,
      normalizeUrl,
      isCacheableUrl,
      tagsForUrl,
      makeKey,
      hydrateFromIdb,
      get,
      put,
      isInflight,
      fetchFragment,
      invalidate,
      clearAll,
      size: () => mem.size,
      keys: () => Array.from(mem.keys()),
    };
  }

  // CommonJS export for automated Node unit testing
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { createFragmentCache };
    return;
  }

  // Browser singleton (active on mobile shell)
  if (document.documentElement.dataset.clientShell !== "mobile") return;

  const cache = createFragmentCache({ window: root, document });
  cache.hydrateFromIdb();

  // Clear persisted fragment cache completely on logout so shared devices never leak views.
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!form || !form.getAttribute) return;
    const action = form.getAttribute("action") || "";
    const method = (form.getAttribute("method") || "get").toLowerCase();
    if (action.includes("/logout")) {
      cache.clearAll();
      return;
    }
    if (method !== "get") {
      cache.invalidate("all");
    }
  });

  root.SnapBoxFragmentCache = cache;
})(typeof window !== "undefined" ? window : globalThis);
