/* SnapBox · HTMX Persistent-Shell Coordinator, Read-Fragment Cache Integration,
   Ghost/Skeleton Lifecycle & Request De-Duplication (Mobile Field Shell)
   - Serves fresh cached fragments in 0ms with ZERO server requests on repeated tab switches.
   - Serves stale cached fragments in 0ms and runs ONE deduplicated SWR background fetch.
   - Evicts stale cached keys on confirmed scan/check-in/check-out/encode/verify/edit/
     approval mutations or offline queue replay, refreshing ONLY the active view's fragment.
   - Delays skeleton/ghost states by 180ms inside target containers (never blocks offline
     banner or 204 HX-Redirect auth/Admin Mode redirects).
   - Releases @zxing/browser camera tracks before route swaps or history restores. */
(function () {
  "use strict";

  if (document.documentElement.dataset.clientShell !== "mobile") return;

  const SKELETON_DELAY_MS = 180;
  const progressBar = document.getElementById("sb-top-progress");
  const loadedStyles = new Set();
  const loadedScripts = new Set();

  const skeletonTimers = new WeakMap();
  const inflightGetByTarget = new Map(); // targetId -> normalizedRequestPath
  let progressTimer = null;

  function cacheApi() {
    return window.SnapBoxFragmentCache || null;
  }

  function recordPath(set, rawUrl) {
    if (!rawUrl) return;
    try {
      set.add(new URL(rawUrl, window.location.origin).pathname);
    } catch (_) {
      // Ignore malformed URLs
    }
  }

  document.querySelectorAll('link[rel="stylesheet"][href]').forEach((el) => {
    recordPath(loadedStyles, el.getAttribute("href"));
  });
  document.querySelectorAll("script[src]").forEach((el) => {
    recordPath(loadedScripts, el.getAttribute("src"));
  });

  function showProgress() {
    if (!progressBar) return;
    window.clearTimeout(progressTimer);
    progressTimer = window.setTimeout(() => {
      progressBar.hidden = false;
      progressBar.classList.add("is-active");
    }, SKELETON_DELAY_MS);
  }

  function hideProgress() {
    window.clearTimeout(progressTimer);
    progressTimer = null;
    if (!progressBar) return;
    progressBar.classList.remove("is-active");
    progressBar.hidden = true;
  }

  /* ---------- Delayed Skeleton / Ghost Lifecycle ---------- */

  function inferSkeletonKind(elt, target, requestPath) {
    const explicit =
      (elt && elt.getAttribute && elt.getAttribute("data-skeleton-kind")) ||
      (target && target.getAttribute && target.getAttribute("data-skeleton-kind"));
    if (explicit) return explicit;

    const targetId = (target && target.id) || "";
    if (targetId === "field-lookup-result" || targetId === "scanner-result-slot") {
      return "scan-card";
    }
    if (targetId === "mobile-admin-alert-detail") return "scan-card";
    if (targetId === "mobile-admin-alert-list") return "alerts";
    if (targetId === "field-custody-list") return "custody";
    if (targetId === "mobile-menu-subview-slot") return "menu";

    const path = String(requestPath || "");
    if (path.includes("/menu")) return "menu";
    if (path.includes("/field/custody")) return "custody";
    if (path.includes("/integrity/alerts")) return "alerts";
    if (path.includes("/field/lookup")) return "scan-card";
    return "field";
  }

  function clearSkeleton(target) {
    if (!target) return;
    const timer = skeletonTimers.get(target);
    if (timer) {
      window.clearTimeout(timer);
      skeletonTimers.delete(target);
    }
    target.classList.remove("is-sb-loading");
    target.removeAttribute("aria-busy");
    target.querySelectorAll(":scope > [data-sb-skeleton]").forEach((node) => node.remove());
  }

  function scheduleSkeleton(target, kind, { inline = false, delayMs = SKELETON_DELAY_MS } = {}) {
    if (!target) return;
    clearSkeleton(target);
    const tpl =
      document.getElementById(`sb-skeleton-tpl-${kind}`) ||
      document.getElementById("sb-skeleton-tpl-field");
    if (!tpl || !tpl.content) return;

    const timer = window.setTimeout(() => {
      skeletonTimers.delete(target);
      if (!target.isConnected) return;
      target.classList.add("sb-skeleton-host", "is-sb-loading");
      target.setAttribute("aria-busy", "true");
      const frag = tpl.content.cloneNode(true);
      const stage = frag.querySelector("[data-sb-skeleton]");
      if (stage && inline) {
        stage.classList.remove("sb-skeleton-stage--overlay");
        stage.classList.add("sb-skeleton-stage--inline");
      }
      target.prepend(frag);
    }, delayMs);

    skeletonTimers.set(target, timer);
  }

  window.SnapBoxSkeleton = {
    schedule: scheduleSkeleton,
    clear: clearSkeleton,
  };

  /* ---------- Shell Helpers ---------- */

  function closePopoversAndPauseScanner() {
    document.querySelectorAll("[data-notif-popover]").forEach((pop) => {
      pop.hidden = true;
    });
    document.querySelectorAll("[data-notif-toggle]").forEach((btn) => {
      btn.setAttribute("aria-expanded", "false");
    });
    window.dispatchEvent(new CustomEvent("snapbox:scanner:pause"));
  }

  function syncBottomNavActive(targetUrl) {
    const nav = document.querySelector(".bottom-nav");
    if (!nav) return;
    let targetPath = window.location.pathname;
    if (targetUrl) {
      try {
        targetPath = new URL(targetUrl, window.location.origin).pathname;
      } catch (_) {
        // Keep current path
      }
    }
    nav.querySelectorAll("a.bottom-nav__item").forEach((link) => {
      let itemPath;
      try {
        itemPath = new URL(link.href, window.location.origin).pathname;
      } catch (_) {
        return;
      }
      const isMatch = itemPath === targetPath;
      link.classList.toggle("is-active", isMatch);
      if (isMatch) {
        link.setAttribute("aria-current", "page");
      } else {
        link.removeAttribute("aria-current");
      }
    });
  }

  function hoistStylesheetsFromRoot(root) {
    if (!root) return;
    root.querySelectorAll('link[rel="stylesheet"][href]').forEach((link) => {
      const href = link.getAttribute("href");
      let pathname = "";
      try {
        pathname = new URL(href, window.location.origin).pathname;
      } catch (_) {
        link.remove();
        return;
      }
      if (loadedStyles.has(pathname)) {
        link.remove();
        return;
      }
      loadedStyles.add(pathname);
      const clone = document.createElement("link");
      clone.rel = "stylesheet";
      clone.href = href;
      link.remove();
      document.head.appendChild(clone);
    });
  }

  function hoistAndDedupeFragmentAssets(container, options) {
    if (!container) return;
    const executeScripts = Boolean(options && options.executeScripts);

    hoistStylesheetsFromRoot(container);

    const fragmentModal = container.querySelector("#photo-capture-modal");
    if (fragmentModal) {
      const existing = document.body.querySelector(":scope > #photo-capture-modal");
      if (existing) {
        fragmentModal.remove();
      } else {
        document.body.appendChild(fragmentModal);
      }
    }

    container.querySelectorAll("script[src]").forEach((scriptEl) => {
      const src = scriptEl.getAttribute("src");
      let pathname = "";
      try {
        pathname = new URL(src, window.location.origin).pathname;
      } catch (_) {
        scriptEl.remove();
        return;
      }
      if (loadedScripts.has(pathname)) {
        scriptEl.remove();
        return;
      }
      loadedScripts.add(pathname);
      scriptEl.remove();
      if (executeScripts) {
        const fresh = document.createElement("script");
        fresh.src = src;
        fresh.defer = true;
        document.body.appendChild(fresh);
      }
    });
  }

  function isPageContentTarget(target) {
    return Boolean(target && target.id === "sb-page-content");
  }

  function isSkeletonEligibleTarget(target) {
    if (!target || !target.id) return false;
    return (
      target.id === "sb-page-content" ||
      target.id === "field-custody-list" ||
      target.id === "field-lookup-result" ||
      target.id === "mobile-admin-alert-list" ||
      target.id === "mobile-admin-alert-detail" ||
      target.id === "mobile-menu-subview-slot"
    );
  }

  function isCacheableTarget(target) {
    if (!target || !target.id) return false;
    return (
      target.id === "sb-page-content" ||
      target.id === "field-custody-list" ||
      target.id === "field-lookup-result" ||
      target.id === "mobile-menu-subview-slot"
    );
  }

  function isUserTypingInside(container) {
    const active = document.activeElement;
    if (!container || !active || !container.contains(active)) return false;
    const tag = active.tagName;
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || active.isContentEditable;
  }

  function serializeHeadAssets(doc) {
    let prefix = "";
    const titleEl = doc.querySelector("title");
    if (titleEl) prefix += titleEl.outerHTML;
    if (doc.head) {
      doc.head.querySelectorAll('link[rel="stylesheet"][href]').forEach((link) => {
        prefix += link.outerHTML;
      });
    }
    return prefix;
  }

  function stripLoadedScriptsFromHtml(rawHtml) {
    if (!rawHtml || loadedScripts.size === 0) return rawHtml;
    const parser = new DOMParser();
    const doc = parser.parseFromString(rawHtml, "text/html");
    let modified = false;
    doc.querySelectorAll("script[src]").forEach((s) => {
      try {
        const pathname = new URL(s.getAttribute("src"), window.location.origin).pathname;
        if (loadedScripts.has(pathname)) {
          s.remove();
          modified = true;
        }
      } catch (_) {
        // Ignore
      }
    });
    if (!modified) return rawHtml;
    return serializeHeadAssets(doc) + doc.body.innerHTML;
  }

  function applyCachedFragment(target, rawHtml, { pushUrl = "", scrollTop = false, skipIfTyping = false } = {}) {
    if (!target) return false;
    if (skipIfTyping && isUserTypingInside(target)) return false;

    const parser = new DOMParser();
    const doc = parser.parseFromString(stripLoadedScriptsFromHtml(rawHtml), "text/html");
    const titleEl = doc.querySelector("title");
    if (titleEl && titleEl.textContent) {
      document.title = titleEl.textContent.trim();
    }
    if (doc.head) {
      hoistStylesheetsFromRoot(doc.head);
    }

    let nextHtml = doc.body.innerHTML;
    if (
      target.id === "field-custody-list" &&
      doc.body.firstElementChild &&
      doc.body.firstElementChild.id === "field-custody-list"
    ) {
      const innerRoot = doc.body.firstElementChild;
      const activeTab = innerRoot.getAttribute("data-active-tab");
      if (activeTab) target.setAttribute("data-active-tab", activeTab);
      nextHtml = innerRoot.innerHTML;
    }
    if (skipIfTyping && target.innerHTML === nextHtml) return false;

    clearSkeleton(target);
    target.innerHTML = nextHtml;
    hoistAndDedupeFragmentAssets(target, { executeScripts: true });

    if (window.htmx && typeof window.htmx.process === "function") {
      window.htmx.process(target);
    }
    window.dispatchEvent(new CustomEvent("snapbox:fragment-mounted", { detail: { target } }));

    if (pushUrl && window.history && window.history.pushState) {
      const fullTarget = new URL(pushUrl, window.location.origin).toString();
      if (window.location.href !== fullTarget) {
        window.history.pushState({ sbCached: true, url: fullTarget }, "", fullTarget);
      }
    }

    if (isPageContentTarget(target)) {
      syncBottomNavActive(pushUrl || window.location.pathname);
      if (scrollTop) window.scrollTo(0, 0);
    } else if (target.id === "mobile-menu-subview-slot") {
      const injected = target.querySelector(".subview-page");
      const menuView = document.getElementById("mainMenuView");
      if (injected && menuView) {
        menuView.hidden = true;
        injected.hidden = false;
        if (scrollTop) window.scrollTo(0, 0);
      }
    }

    if (window.SnapBoxOfflineQueue && typeof window.SnapBoxOfflineQueue.refresh === "function") {
      window.SnapBoxOfflineQueue.refresh();
    }
    return true;
  }

  function refreshActiveViewOnly() {
    const api = cacheApi();
    const pageContent = document.getElementById("sb-page-content");
    if (!api || !pageContent) return;
    const currentUrl = window.location.pathname + window.location.search;
    if (!api.isCacheableUrl(currentUrl)) return;

    api.fetchFragment("sb-page-content", currentUrl).then((res) => {
      if (!res) return;
      if (res.hxRedirect) {
        window.location.assign(res.hxRedirect);
        return;
      }
      if (!res.ok || !res.html) return;
      if (window.location.pathname + window.location.search !== currentUrl) return;
      applyCachedFragment(pageContent, res.html, { skipIfTyping: true });
    });
  }

  function handleMutationInvalidation(detail) {
    const api = cacheApi();
    if (!api) return;
    const tags = (detail && detail.tags) || "all";
    const refreshActive = detail && detail.refreshActive === false ? false : true;
    const activeKey = api.makeKey("sb-page-content", window.location.pathname + window.location.search);
    const removed = api.invalidate(tags);
    if (refreshActive && (removed.includes(activeKey) || tags === "all")) {
      refreshActiveViewOnly();
    }
  }

  function releaseInflight(target) {
    if (target && target.id) {
      inflightGetByTarget.delete(target.id);
    }
  }

  /* ---------- HTMX Lifecycle Wiring ---------- */

  document.addEventListener("htmx:beforeRequest", (event) => {
    const detail = event.detail || {};
    const target = detail.target;
    const elt = detail.elt;
    const verb = ((detail.requestConfig && detail.requestConfig.verb) || "get").toLowerCase();
    const reqPath = (detail.pathInfo && detail.pathInfo.requestPath) || "";
    const api = cacheApi();

    if (verb === "get" && target && target.id && reqPath) {
      // 1. Check read-fragment cache (fresh -> 0ms reuse, 0 server hits; stale -> 0ms + SWR)
      if (api && isCacheableTarget(target) && api.isCacheableUrl(reqPath)) {
        const hit = api.get(target.id, reqPath);
        if (hit.status === "fresh" || hit.status === "stale") {
          event.preventDefault();
          const shouldPush =
            elt &&
            elt.getAttribute &&
            elt.getAttribute("hx-push-url") === "true";
          if (isPageContentTarget(target)) {
            closePopoversAndPauseScanner();
          }
          applyCachedFragment(target, hit.entry.html, {
            pushUrl: shouldPush ? reqPath : "",
            scrollTop: isPageContentTarget(target) || target.id === "mobile-menu-subview-slot",
          });

          if (hit.status === "stale") {
            const expectedPath = api.normalizeUrl(reqPath);
            api.fetchFragment(target.id, reqPath).then((res) => {
              if (!res) return;
              if (res.hxRedirect) {
                window.location.assign(res.hxRedirect);
                return;
              }
              if (!res.ok || !res.html) return;
              if (
                isPageContentTarget(target) &&
                api.normalizeUrl(window.location.pathname + window.location.search) !== expectedPath
              ) {
                return;
              }
              applyCachedFragment(target, res.html, { skipIfTyping: true });
            });
          }
          return;
        }

        // 2. Deduplicate concurrent in-flight GET fetches
        if (api.isInflight(target.id, reqPath)) {
          event.preventDefault();
          return;
        }
      }

      if (inflightGetByTarget.get(target.id) === reqPath) {
        event.preventDefault();
        return;
      }
      inflightGetByTarget.set(target.id, reqPath);
    }

    if (isPageContentTarget(target)) {
      closePopoversAndPauseScanner();
      if (reqPath) syncBottomNavActive(reqPath);
      showProgress();
    }

    if (isSkeletonEligibleTarget(target)) {
      const kind = inferSkeletonKind(elt, target, reqPath);
      const inline = !isPageContentTarget(target);
      scheduleSkeleton(target, kind, { inline });
    }
  });

  document.addEventListener("htmx:beforeSwap", (event) => {
    const target = event.detail && event.detail.target;
    if (!isPageContentTarget(target)) return;
    if (typeof event.detail.serverResponse !== "string") return;
    event.detail.serverResponse = stripLoadedScriptsFromHtml(event.detail.serverResponse);
  });

  document.addEventListener("htmx:afterSwap", (event) => {
    const detail = event.detail || {};
    const target = detail.target;
    const xhr = detail.xhr;
    const reqPath =
      (detail.pathInfo && detail.pathInfo.requestPath) ||
      (detail.requestConfig && detail.requestConfig.path) ||
      "";
    const verb = ((detail.requestConfig && detail.requestConfig.verb) || "get").toLowerCase();

    clearSkeleton(target);
    releaseInflight(target);

    // Store eligible 200 GET fragments in the client read cache.
    const api = cacheApi();
    if (
      api &&
      verb === "get" &&
      xhr &&
      xhr.status === 200 &&
      target &&
      target.id &&
      isCacheableTarget(target) &&
      reqPath &&
      api.isCacheableUrl(reqPath)
    ) {
      const headersAdapter = {
        get: (name) => (typeof xhr.getResponseHeader === "function" ? xhr.getResponseHeader(name) : ""),
      };
      api.put(target.id, reqPath, xhr.responseText || target.innerHTML, headersAdapter);
    }

    if (!isPageContentTarget(target)) return;
    hideProgress();
    hoistAndDedupeFragmentAssets(target, { executeScripts: false });
    window.dispatchEvent(new CustomEvent("snapbox:fragment-mounted", { detail: { target } }));
    syncBottomNavActive(window.location.pathname);
    if (window.SnapBoxOfflineQueue && typeof window.SnapBoxOfflineQueue.refresh === "function") {
      window.SnapBoxOfflineQueue.refresh();
    }
  });

  function handleSettledOrError(event) {
    const detail = event.detail || {};
    const target = detail.target;
    const xhr = detail.xhr;
    const verb = ((detail.requestConfig && detail.requestConfig.verb) || "get").toLowerCase();

    clearSkeleton(target);
    releaseInflight(target);
    if (!target || isPageContentTarget(target)) {
      hideProgress();
      if (
        isPageContentTarget(target) &&
        (event.type !== "htmx:afterRequest" || !xhr || xhr.status === 0 || xhr.status >= 400)
      ) {
        syncBottomNavActive(window.location.pathname);
      }
    }

    // Invalidate on confirmed non-GET HTMX mutations or explicit server header.
    const mutatedHeader =
      xhr && typeof xhr.getResponseHeader === "function"
        ? xhr.getResponseHeader("X-SnapBox-Mutated")
        : "";
    if (
      event.type === "htmx:afterRequest" &&
      xhr &&
      xhr.status >= 200 &&
      xhr.status < 400 &&
      (mutatedHeader === "1" || verb !== "get")
    ) {
      handleMutationInvalidation({ tags: "all", refreshActive: false });
    }
  }

  document.addEventListener("htmx:afterRequest", handleSettledOrError);
  document.addEventListener("htmx:responseError", handleSettledOrError);
  document.addEventListener("htmx:sendError", handleSettledOrError);
  document.addEventListener("htmx:abort", handleSettledOrError);

  document.addEventListener("htmx:historyRestore", () => {
    const pageContent = document.getElementById("sb-page-content");
    hideProgress();
    inflightGetByTarget.clear();
    clearSkeleton(pageContent);
    if (pageContent) {
      hoistAndDedupeFragmentAssets(pageContent, { executeScripts: false });
      window.dispatchEvent(
        new CustomEvent("snapbox:fragment-mounted", { detail: { target: pageContent } })
      );
    }
    closePopoversAndPauseScanner();
    syncBottomNavActive(window.location.pathname);
    if (window.SnapBoxOfflineQueue && typeof window.SnapBoxOfflineQueue.refresh === "function") {
      window.SnapBoxOfflineQueue.refresh();
    }
  });

  // Tag the initial history entry as non-HTMX so Back to the entry page restores
  // cleanly into #sb-page-content without racing HTMX's own popstate handler.
  if (window.history && window.history.replaceState && !window.history.state) {
    try {
      window.history.replaceState(
        { sbCached: true, url: window.location.href },
        "",
        window.location.href
      );
    } catch (_) {
      // Ignore History API restrictions
    }
  }

  // Handle browser Back/Forward for cached (non-HTMX) pushState entries without
  // racing HTMX's own history restoration.
  window.addEventListener("popstate", (event) => {
    if (event && event.state && event.state.htmx) return;
    const pageContent = document.getElementById("sb-page-content");
    if (!pageContent) return;
    const url = window.location.pathname + window.location.search;
    const api = cacheApi();
    closePopoversAndPauseScanner();
    if (api && api.isCacheableUrl(url)) {
      const hit = api.get("sb-page-content", url);
      if (hit.status === "fresh" || hit.status === "stale") {
        applyCachedFragment(pageContent, hit.entry.html, { scrollTop: false });
        if (hit.status === "stale") {
          const expectedPath = api.normalizeUrl(url);
          api.fetchFragment("sb-page-content", url).then((res) => {
            if (!res) return;
            if (res.hxRedirect) {
              window.location.assign(res.hxRedirect);
              return;
            }
            if (!res.ok || !res.html) return;
            if (
              api.normalizeUrl(window.location.pathname + window.location.search) !==
              expectedPath
            ) {
              return;
            }
            applyCachedFragment(pageContent, res.html, { skipIfTyping: true });
          });
        }
        return;
      }
    }
    if (window.htmx && typeof window.htmx.ajax === "function") {
      window.htmx.ajax("GET", url, { target: "#sb-page-content", swap: "innerHTML" });
    } else {
      window.location.reload();
    }
  });

  // Mutation-based invalidation from scanner actions, offline replay, or HX-Trigger.
  window.addEventListener("snapbox:data-mutated", (event) => {
    handleMutationInvalidation((event && event.detail) || {});
  });
  document.body.addEventListener("snapbox:data-mutated", (event) => {
    handleMutationInvalidation((event && event.detail) || {});
  });

  // Seed current initial view into cache when allowlisted so returning to it is 0ms.
  const initialApi = cacheApi();
  const initialContent = document.getElementById("sb-page-content");
  const initialUrl = window.location.pathname + window.location.search;
  if (
    initialApi &&
    initialContent &&
    initialApi.isCacheableUrl(initialUrl) &&
    !document.querySelector("[data-admin-alerts-mobile]") &&
    !document.getElementById("mainMenuView")
  ) {
    const titleTag = document.title ? `<title>${document.title}</title>` : "";
    initialApi.put("sb-page-content", initialUrl, titleTag + initialContent.innerHTML);
  }
})();
