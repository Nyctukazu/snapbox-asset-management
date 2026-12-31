/* SnapBox Service Worker: offline app shell, @zxing/browser precache, and safe read-only page caching.
   NEVER caches Admin Mode pages, auth endpoints, CSV/PDF exports, or non-GET mutations. */

const SHELL_CACHE = "snapbox-shell-v20";
const PAGE_CACHE = "snapbox-pages-v20";
const OFFLINE_URL = "/offline/";

const PRECACHE = [
  OFFLINE_URL,
  "/manifest.json",
  "/static/css/tokens.css",
  "/static/css/role-tags.css",
  "/static/css/base.css",
  "/static/css/shell.css",
  "/static/css/nav.css",
  "/static/css/mobile_field.css",
  "/static/css/skeleton.css",
  "/static/css/photo_picker.css",
  "/static/css/scanner.css",
  "/static/css/desktop_panel.css",
  "/static/operations/css/scanner_operations.css",
  "/static/js/htmx.min.js",
  "/static/js/nav.js",
  "/static/js/fragment_cache.js",
  "/static/js/mobile_nav.js",
  "/static/js/photo_picker.js",
  "/static/js/scanner.js",
  "/static/js/network_status.js",
  "/static/operations/js/offline_queue.js",
  "/static/operations/js/qr_scanner.js",
  "/static/operations/js/vendor/zxing-browser.min.js",
  "/static/img/icon-192.png",
  "/static/img/menu/profile.svg",
  "/static/img/menu/security-shackle.svg",
  "/static/img/menu/security-body.svg",
  "/static/img/menu/notifications.svg",
  "/static/img/menu/labels.svg",
  "/static/img/menu/reports.svg",
  "/static/img/menu/locations.svg",
  "/static/img/menu/about.svg",
  "/static/img/menu/privacy.svg",
  "/static/img/menu/help.svg",
  "/static/img/menu/admin.svg",
];

const NO_CACHE_PREFIXES = [
  "/admin/",
  "/admin-mode/",
  "/accounts/admin/",
  "/core/admin/",
  "/integrity/admin/",
  "/integrity/alerts/",
  "/accounts/login/",
  "/accounts/logout/",
  "/accounts/register/",
  "/accounts/pending/",
  "/accounts/reset-password/",
  "/accounts/password-reset/",
  "/accounts/verify/",
  "/accounts/success/",
  "/accounts/accept-terms/",
  "/accounts/profile/",
  "/accounts/security/",
  "/operations/scanner/",
];

function isSensitiveOrNoCache(url, response) {
  const path = url.pathname;
  if (
    NO_CACHE_PREFIXES.some(
      (prefix) => path === prefix.slice(0, -1) || path.startsWith(prefix)
    )
  ) {
    return true;
  }
  if (
    url.searchParams.get("export") === "csv" ||
    path.includes("/labels/pdf") ||
    path.includes("/reports/export")
  ) {
    return true;
  }
  if (response) {
    if (
      response.status !== 200 ||
      response.redirected ||
      response.type === "opaqueredirect"
    ) {
      return true;
    }
    const cacheControl = (response.headers.get("Cache-Control") || "").toLowerCase();
    if (cacheControl.includes("no-store")) {
      return true;
    }
  }
  return false;
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(SHELL_CACHE).then((cache) =>
      Promise.allSettled(
        PRECACHE.map((url) =>
          cache.add(new Request(url, { cache: "reload" }))
        )
      )
    )
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  const keep = new Set([SHELL_CACHE, PAGE_CACHE]);
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => !keep.has(key)).map((key) => caches.delete(key)))
    )
  );
  self.clients.claim();
});

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "CLEAR_PAGE_CACHE") {
    event.waitUntil(caches.delete(PAGE_CACHE));
  }
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  // Never intercept or cache mutations (POST/PUT/PATCH/DELETE) or cross-origin requests.
  if (req.method !== "GET") return;

  let url;
  try {
    url = new URL(req.url);
  } catch (_) {
    return;
  }
  if (url.origin !== self.location.origin) return;
  // Never intercept or cache the Service Worker script itself.
  if (url.pathname === "/serviceworker.js") return;

  // App shell static assets & manifest: cache-first with background revalidation (SWR)
  // keyed by pathname (no ?v= query) so precached assets hit immediately with zero duplicates.
  if (url.pathname.startsWith("/static/") || url.pathname === "/manifest.json") {
    const cacheKey = new Request(url.origin + url.pathname);
    event.respondWith(
      caches.match(cacheKey).then((cached) => {
        const networkUpdate = fetch(req)
          .then((res) => {
            if (res && res.ok) {
              const copy = res.clone();
              caches.open(SHELL_CACHE).then((cache) => cache.put(cacheKey, copy));
            }
            return res;
          })
          .catch(() => null);

        if (cached) {
          event.waitUntil(networkUpdate);
          return cached;
        }
        return networkUpdate.then(
          (res) => res || caches.match(cacheKey, { ignoreSearch: true })
        );
      })
    );
    return;
  }

  // HTML / HTMX navigation requests: network-first with safe read-only cache fallback.
  const isHtmx = req.headers.get("HX-Request") === "true";
  const acceptsHtml = (req.headers.get("Accept") || "").includes("text/html");
  if (req.mode === "navigate" || isHtmx || acceptsHtml) {
    if (isSensitiveOrNoCache(url)) {
      event.respondWith(
        fetch(req).catch(async () => {
          if (req.mode === "navigate") {
            const offlinePage = await caches.match(OFFLINE_URL);
            if (offlinePage) return offlinePage;
            return new Response(
              "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>Offline | SnapBox</title></head><body><h1>Offline</h1><p>Reconnect to continue.</p></body></html>",
              { status: 503, headers: { "Content-Type": "text/html; charset=utf-8" } }
            );
          }
          return new Response(
            '<div class="sb-offline-fragment" role="status" aria-live="polite"><strong>Offline</strong> — Reconnect to load this view.</div>',
            {
              status: 503,
              headers: {
                "Content-Type": "text/html; charset=utf-8",
                "X-SnapBox-Offline-Fallback": "true",
              },
            }
          );
        })
      );
      return;
    }

    event.respondWith(
      fetch(req)
        .then((res) => {
          const contentType = (res.headers.get("Content-Type") || "").toLowerCase();
          // Cache only full read-only navigation documents; never mix HTMX partial fragments
          // into PAGE_CACHE under the same URL key.
          if (
            !isHtmx &&
            res.ok &&
            contentType.includes("text/html") &&
            !isSensitiveOrNoCache(url, res)
          ) {
            const copy = res.clone();
            caches.open(PAGE_CACHE).then((cache) => cache.put(req, copy));
          }
          return res;
        })
        .catch(async () => {
          const cachedPage = await caches.match(req);
          if (cachedPage) {
            const headers = new Headers(cachedPage.headers);
            headers.set("X-SnapBox-From-Cache", "true");
            return new Response(await cachedPage.blob(), {
              status: cachedPage.status,
              statusText: cachedPage.statusText,
              headers,
            });
          }
          if (req.mode === "navigate") {
            const offlinePage = await caches.match(OFFLINE_URL);
            if (offlinePage) return offlinePage;
          }
          return new Response(
            '<div class="sb-offline-fragment" role="status" aria-live="polite"><strong>Offline</strong> — This view is not cached yet. Reconnect and try again.</div>',
            {
              status: 503,
              headers: {
                "Content-Type": "text/html; charset=utf-8",
                "X-SnapBox-Offline-Fallback": "true",
              },
            }
          );
        })
    );
  }
});
