/* SnapBox · Desktop Right Panel Controller (Inventory & Custodian)
   Strictly active on hover/fine-pointer desktop devices so mobile keeps full-page navigation. */
(() => {
  const workspace = document.querySelector("[data-desktop-workspace]");
  if (!workspace) return;

  const panel = workspace.querySelector("[data-desktop-panel]");
  const panelBody = workspace.querySelector("[data-panel-body]");
  if (!panel || !panelBody) return;

  const mode = workspace.dataset.desktopWorkspace;
  const desktopMQ = window.matchMedia("(hover: hover) and (pointer: fine)");
  const isDesktop = () => desktopMQ.matches;

  let lastDetailHtml = panelBody.innerHTML.trim() ? panelBody.innerHTML : "";
  let lastDetailUrl = window.location.href;
  let activeRequestId = 0;

  const isOverlayOpen = () => {
    const openDialog = document.querySelector("dialog[open]");
    if (openDialog) return true;
    const photoModal = document.getElementById("photo-capture-modal");
    if (photoModal && !photoModal.hidden) return true;
    const scannerOverlay = document.getElementById("scanner-overlay");
    if (scannerOverlay && !scannerOverlay.hidden) return true;
    return false;
  };

  const setCardSelection = (activeCard) => {
    workspace.querySelectorAll(".inv-card, .custodian-card").forEach((card) => {
      const selected = card === activeCard;
      card.classList.toggle("is-selected", selected);
      if (selected) card.setAttribute("aria-current", "true");
      else card.removeAttribute("aria-current");
    });
  };

  const closePanel = () => {
    workspace.classList.add("is-panel-closed");
    workspace.classList.remove("is-panel-form");
    setCardSelection(null);
  };

  const restoreDetailOrClose = () => {
    if (lastDetailHtml && lastDetailHtml.trim()) {
      panelBody.innerHTML = lastDetailHtml;
      workspace.classList.remove("is-panel-form", "is-panel-closed");
      panel.scrollTop = 0;
    } else {
      closePanel();
    }
  };

  const showLoading = (title) => {
    workspace.classList.remove("is-panel-closed");
    panelBody.innerHTML = `
      <div class="desktop-panel-loading" role="status" aria-live="polite">
        <div class="desktop-panel-form__header">
          <button type="button" class="desktop-panel__back" data-panel-back aria-label="Back" title="Back">‹</button>
          <h2>${escapeHtml(title || "Loading")}</h2>
          <button type="button" class="desktop-panel__close" data-panel-close aria-label="Close panel" title="Close panel">×</button>
        </div>
        <p class="desktop-panel-loading__text">Loading…</p>
      </div>
    `;
    panel.scrollTop = 0;
  };

  const escapeHtml = (value) =>
    String(value || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const extractTitle = (section, fallbackTitle) => {
    const heading = section.querySelector(".ad-head h1, .ce-header h1, .custodian-detail-title");
    if (heading) {
      const text = heading.textContent.replace(/\s+/g, " ").trim();
      if (text) return text;
    }
    return fallbackTitle || "Details";
  };

  const renderContentInPanel = (html, url, fallbackTitle) => {
    const parser = new DOMParser();
    const doc = parser.parseFromString(html, "text/html");
    const section = doc.querySelector("section.ae, section.ce-page, section.ad, section.custodian-detail-page");
    if (!section) {
      window.location.assign(url);
      return;
    }

    const title = extractTitle(section, fallbackTitle);
    const editLinkFromHead = section.querySelector(".ad-head .ad-edit-link");
    const standaloneEditHtml = editLinkFromHead ? editLinkFromHead.outerHTML : "";
    section
      .querySelectorAll(".ad-head, .ce-header, .custodian-back, .custodian-detail-title")
      .forEach((el) => el.remove());

    section.querySelectorAll('a[href^="?"]').forEach((link) => {
      const rawHref = link.getAttribute("href");
      if (!rawHref) return;
      try {
        link.setAttribute("href", new URL(rawHref, url).toString());
      } catch (error) {
        // Keep original href if URL construction fails.
      }
    });

    section.querySelectorAll("form").forEach((form) => {
      if (!form.getAttribute("action")) {
        form.setAttribute("action", url);
      }
      form.setAttribute("data-panel-form", "1");
    });

    const hasBackTarget = Boolean(lastDetailHtml && lastDetailHtml.trim());
    const wrapper = document.createElement("div");
    wrapper.className = "desktop-panel-form";
    wrapper.innerHTML = `
      <header class="desktop-panel-form__header">
        ${
          hasBackTarget
            ? '<button type="button" class="desktop-panel__back" data-panel-back aria-label="Back to details" title="Back to details">‹</button>'
            : ""
        }
        <h2>${escapeHtml(title)}</h2>
        ${standaloneEditHtml}
        <button type="button" class="desktop-panel__close" data-panel-close aria-label="Close panel" title="Close panel">×</button>
      </header>
    `;
    const preservedEdit = wrapper.querySelector(".desktop-panel-form__header .ad-edit-link");
    if (preservedEdit) {
      preservedEdit.classList.add("desktop-panel-form__edit");
      preservedEdit.setAttribute("data-panel-open", "");
      preservedEdit.setAttribute("data-panel-title", "Edit asset");
    }
    wrapper.appendChild(section);

    panelBody.innerHTML = "";
    panelBody.appendChild(wrapper);
    workspace.classList.remove("is-panel-closed");
    workspace.classList.add("is-panel-form");
    panel.scrollTop = 0;

    if (typeof window.SnapBoxInitAssetForm === "function") {
      window.SnapBoxInitAssetForm(panelBody);
    }
  };

  const openFormUrl = async (url, title) => {
    const reqId = ++activeRequestId;
    showLoading(title);
    try {
      const response = await fetch(url, {
        credentials: "same-origin",
        headers: { "X-Requested-With": "SnapBoxPanel" },
      });
      if (reqId !== activeRequestId) return;
      if (!response.ok) {
        window.location.assign(url);
        return;
      }
      const html = await response.text();
      renderContentInPanel(html, response.url || url, title);
    } catch (error) {
      if (reqId !== activeRequestId) return;
      console.error("Failed to open panel form:", error);
      window.location.assign(url);
    }
  };

  const openDetailUrl = async (selectUrl, card) => {
    const reqId = ++activeRequestId;
    if (card) setCardSelection(card);
    workspace.classList.remove("is-panel-closed", "is-panel-form");
    try {
      const response = await fetch(selectUrl, {
        credentials: "same-origin",
        headers: { "X-Requested-With": "SnapBoxPanel" },
      });
      if (reqId !== activeRequestId) return;
      if (!response.ok) {
        if (card && card.href) window.location.assign(card.href);
        return;
      }
      const html = await response.text();
      const parser = new DOMParser();
      const doc = parser.parseFromString(html, "text/html");
      const freshBody = doc.querySelector("[data-panel-body]");
      if (!freshBody) {
        if (card && card.href) window.location.assign(card.href);
        return;
      }
      panelBody.innerHTML = freshBody.innerHTML;
      lastDetailHtml = freshBody.innerHTML;
      lastDetailUrl = selectUrl;
      workspace.classList.remove("is-panel-closed", "is-panel-form");
      panel.scrollTop = 0;
      window.history.replaceState(null, "", selectUrl);
    } catch (error) {
      if (reqId !== activeRequestId) return;
      console.error("Failed to load panel details:", error);
      if (card && card.href) window.location.assign(card.href);
    }
  };

  const extractSelectedId = (responseUrl) => {
    try {
      const pathname = new URL(responseUrl, window.location.origin).pathname;
      if (mode === "inventory") {
        const match = pathname.match(/^\/assets\/asset\/([^/]+)\//);
        if (match) return decodeURIComponent(match[1]);
      } else if (mode === "custodian") {
        const match = pathname.match(/^\/(?:custody\/)?custodian\/(\d+)\//);
        if (match) return match[1];
      }
    } catch (error) {
      return null;
    }
    return null;
  };

  const refreshWorkspace = async (selectedId) => {
    const url = new URL(window.location.href);
    if (selectedId) {
      url.searchParams.set("selected", selectedId);
    }
    const targetUrl = url.pathname + url.search;
    const response = await fetch(targetUrl, {
      credentials: "same-origin",
      headers: { "X-Requested-With": "SnapBoxPanel" },
    });
    if (!response.ok) {
      window.location.assign(targetUrl);
      return;
    }
    const html = await response.text();
    const parser = new DOMParser();
    const doc = parser.parseFromString(html, "text/html");

    const selectors = [
      "#inv-list",
      ".inv-toolbar-count",
      ".inv-results-count",
      ".custodian-overview-stats",
    ];
    for (const selector of selectors) {
      const currentEl = workspace.querySelector(selector);
      const freshEl = doc.querySelector(selector);
      if (currentEl && freshEl) {
        currentEl.innerHTML = freshEl.innerHTML;
      }
    }

    const freshBody = doc.querySelector("[data-panel-body]");
    if (freshBody && freshBody.innerHTML.trim()) {
      panelBody.innerHTML = freshBody.innerHTML;
      lastDetailHtml = freshBody.innerHTML;
      lastDetailUrl = targetUrl;
      workspace.classList.remove("is-panel-closed", "is-panel-form");
    } else {
      lastDetailHtml = "";
      closePanel();
    }
    panel.scrollTop = 0;
    window.history.replaceState(null, "", targetUrl);
  };

  // Delegated clicks inside workspace (desktop only)
  workspace.addEventListener("click", (event) => {
    if (!isDesktop()) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
      return;
    }

    const closeBtn = event.target.closest("[data-panel-close]");
    if (closeBtn) {
      event.preventDefault();
      closePanel();
      return;
    }

    const backBtn = event.target.closest("[data-panel-back]");
    if (backBtn) {
      event.preventDefault();
      restoreDetailOrClose();
      return;
    }

    const cancelLink = event.target.closest(
      ".desktop-panel-form .ae-actions a, .desktop-panel-form .ce-actions a"
    );
    if (cancelLink) {
      event.preventDefault();
      restoreDetailOrClose();
      return;
    }

    const openLink = event.target.closest(
      "[data-panel-open], .desktop-panel-form .ae-report-link, .desktop-panel-form .ad-edit-link, .desktop-panel-form .ad-actions a, .desktop-panel-form .ad-tabs a, .desktop-panel-form .al-actions a, .desktop-panel-form .ar-report-link, .desktop-panel-form .ad-report-button, .desktop-panel-form .aa-more a, .desktop-panel-form .aa-pagination a, .desktop-panel-form .custodian-edit-btn, .desktop-panel-form .custodian-tabs a, .desktop-panel-form .custodian-asset-tabs a, .desktop-panel-form .custodian-pagination a"
    );
    if (openLink && openLink.getAttribute("href")) {
      event.preventDefault();
      const title =
        openLink.dataset.panelTitle ||
        openLink.textContent.replace(/\s+/g, " ").trim();
      openFormUrl(openLink.href, title);
      return;
    }

    const card = event.target.closest(
      "a.inv-card[data-select-url], a.custodian-card[data-select-url]"
    );
    if (card) {
      event.preventDefault();
      openDetailUrl(card.dataset.selectUrl, card);
    }
  });

  // Delegated form submit inside the right panel
  panelBody.addEventListener("submit", async (event) => {
    if (!isDesktop()) return;
    const form = event.target.closest(".desktop-panel-form form");
    if (!form || event.defaultPrevented) return;
    event.preventDefault();

    const submitUrl = form.getAttribute("action") || window.location.href;
    const formData = new FormData(form);
    const isAddCategory = formData.get("add_category") === "1";
    const submitBtn = form.querySelector('button[type="submit"], button:not([type])');
    if (submitBtn) submitBtn.disabled = true;

    try {
      const response = await fetch(submitUrl, {
        method: "POST",
        body: formData,
        credentials: "same-origin",
        headers: { "X-Requested-With": "SnapBoxPanel" },
      });
      const contentType = (response.headers.get("content-type") || "").toLowerCase();
      if (!contentType.includes("text/html")) {
        window.location.assign(response.url || window.location.href);
        return;
      }

      const html = await response.text();
      const parser = new DOMParser();
      const doc = parser.parseFromString(html, "text/html");
      const returnedFormSection = doc.querySelector("section.ae, section.ce-page");
      const hasErrors = Boolean(
        returnedFormSection &&
          returnedFormSection.querySelector(".errorlist, [data-reopen]")
      );
      const stayedOnCreateAfterCategory =
        isAddCategory && returnedFormSection !== null;

      if (hasErrors || stayedOnCreateAfterCategory) {
        const openDialog = panelBody.querySelector("dialog[open]");
        if (openDialog) openDialog.close();
        renderContentInPanel(html, response.url || submitUrl);
        return;
      }

      const selectedId = extractSelectedId(response.url || "");
      await refreshWorkspace(selectedId);
    } catch (error) {
      console.error("Failed to submit panel form:", error);
      if (submitBtn) submitBtn.disabled = false;
      window.location.assign(submitUrl);
    }
  });

  // Escape closes the right panel when no modal/dialog/scanner overlay is open
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !isDesktop()) return;
    if (workspace.classList.contains("is-panel-closed")) return;
    if (isOverlayOpen()) return;
    closePanel();
  });
})();
