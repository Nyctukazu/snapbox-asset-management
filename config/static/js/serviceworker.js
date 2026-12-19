const CACHE = "snapbox-v3";
const OFFLINE_URL = "/offline/";

const PRECACHE = [
  OFFLINE_URL,
  "/static/css/tokens.css",
  "/static/css/base.css",
  "/static/css/shell.css",
  "/static/css/nav.css",
  "/static/js/htmx.min.js",
  "/static/js/nav.js",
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

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(PRECACHE)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  // Pages: try network first, fall back to the offline page
  if (req.mode === "navigate") {
    event.respondWith(fetch(req).catch(() => caches.match(OFFLINE_URL)));
    return;
  }

  // Static files: network-first so JS/CSS updates apply immediately, with offline cache fallback
  if (new URL(req.url).pathname.startsWith("/static/")) {
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res && res.ok) {
            const copy = res.clone();
            caches.open(CACHE).then((c) => c.put(req, copy));
          }
          return res;
        })
        .catch(() => caches.match(req))
    );
  }
});