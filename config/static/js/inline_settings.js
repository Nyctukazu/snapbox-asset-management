(() => {
  const root = document.getElementById("inline-settings-root");
  if (!root) return;

  const panels = root.querySelectorAll(".inline-settings-panel");
  const initials = root.dataset.userInitials || "LC";

  const showPanel = (targetId) => {
    document.documentElement.classList.add("inline-panel-open");
    panels.forEach((panel) => {
      const match = panel.id === targetId;
      panel.hidden = !match;
      if (match) panel.scrollTop = 0;
    });
    document.querySelectorAll(".user-menu__link, .admin-sidebar__link").forEach((link) => {
      const linkTarget = link.getAttribute("data-inline-panel-target");
      if (linkTarget) {
        link.classList.toggle("is-active", linkTarget === targetId);
      } else if (link.classList.contains("admin-sidebar__link")) {
        link.classList.remove("is-active");
      }
    });
    if (targetId === "inline-labels-panel") {
      document.dispatchEvent(new CustomEvent("snapbox:inline-labels-open"));
    }
  };

  const hideAllPanels = () => {
    document.documentElement.classList.remove("inline-panel-open");
    panels.forEach((panel) => {
      panel.hidden = true;
    });
    document.querySelectorAll(".user-menu__link.is-active, .admin-sidebar__link[data-inline-panel-target].is-active").forEach((el) => {
      el.classList.remove("is-active");
    });
    document.querySelectorAll('.admin-sidebar__link[aria-current="page"]').forEach((el) => {
      el.classList.add("is-active");
    });
  };

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const anyModalOpen = Boolean(
      document.querySelector(".inline-loc-modal:not([hidden]), .inline-pdf-modal:not([hidden]), .inline-admin-modal:not([hidden]), .photo-capture-modal:not([hidden])")
    );
    if (anyModalOpen) return;
    const anyPanelOpen = Array.from(panels).some((p) => !p.hidden);
    if (anyPanelOpen) {
      hideAllPanels();
    }
  });

  /* ---------- Panel Routing (Sidebar + Internal CTAs like "CONTACT US") ---------- */
  document.addEventListener("click", (e) => {
    const trigger = e.target.closest("[data-inline-panel-target]");
    if (trigger) {
      const href = trigger.getAttribute("href");
      if (!href || href.startsWith("#")) {
        e.preventDefault();
        showPanel(trigger.getAttribute("data-inline-panel-target"));
      }
      return;
    }

    if (e.target.closest("[data-close-inline-panels]")) {
      hideAllPanels();
      return;
    }

    const otherNav = e.target.closest(".user-menu__link:not([data-inline-panel-target]), .admin-sidebar__link:not([data-inline-panel-target]), .desktop-nav__tab, .app-header__brand");
    if (otherNav) {
      hideAllPanels();
    }
  });

  /* ---------- 1. Manage Profile: Avatar Preview & Camera handled by photo_picker.js ---------- */

  /* ---------- 4. Manage Labels: Range/Selected Toggle, Live DB Pool & PDF Export ---------- */
  const labelsPanel = document.getElementById("inline-labels-panel");
  if (labelsPanel) {
    const labelsDataUrl = labelsPanel.dataset.labelsDataUrl || "";
    const labelsPdfUrl = labelsPanel.dataset.labelsPdfUrl || "";
    const setupCard = document.getElementById("inline-labels-setup-card");
    const sourceBtns = labelsPanel.querySelectorAll("[data-label-source]");
    const rangeFrom = document.getElementById("inline_label_from");
    const rangeTo = document.getElementById("inline_label_to");
    const includeBtns = labelsPanel.querySelectorAll("[data-include-toggle]");
    const statusFilterBtns = labelsPanel.querySelectorAll("[data-label-status-filter]");
    const searchInput = document.getElementById("inline-labels-search");
    const tableBody = labelsPanel.querySelector("#inline-labels-table tbody");
    const unusedCountEl = document.getElementById("inline-labels-unused-count");
    const usedCountEl = document.getElementById("inline-labels-used-count");
    const statusNoteEl = document.getElementById("inline-labels-status-note");
    const previewBtn = document.getElementById("inline-open-pdf-preview");
    const selectedCountEls = [
      document.getElementById("inline-labels-selected-count"),
      document.getElementById("inline-labels-sub-count"),
    ];

    const pdfModal = document.getElementById("inline-pdf-modal");
    const pdfMeta = document.getElementById("inline-pdf-modal-meta");
    const pdfSummary = document.getElementById("inline-pdf-sheet-summary");
    const pdfGrid = document.getElementById("inline-pdf-sheet-grid");
    const pdfPrintBtn = document.getElementById("inline-pdf-print-btn");

    let activeSourceMode = "range";
    let activeStatusFilter = "all";
    let canExportLabels = false;
    let searchTimer = null;
    const selectedCodes = new Set();

    const updateSelectedCount = () => {
      const count = selectedCodes.size;
      selectedCountEls.forEach((el) => {
        if (el) el.textContent = String(count);
      });
    };

    const renderLabelsRows = (items) => {
      if (!tableBody) return;
      tableBody.innerHTML = "";
      if (!items || !items.length) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 4;
        td.className = "inline-settings__muted";
        td.textContent = "No QR labels match the current filter.";
        tr.appendChild(td);
        tableBody.appendChild(tr);
        return;
      }

      items.forEach((item) => {
        const tr = document.createElement("tr");
        tr.dataset.code = item.code || "";
        tr.dataset.status = item.status || "unused";

        const tdCheck = document.createElement("td");
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.className = "inline-labels__checkbox";
        cb.checked = selectedCodes.has(item.code);
        cb.setAttribute("aria-label", `Select ${item.code}`);
        cb.addEventListener("change", () => {
          if (cb.checked) selectedCodes.add(item.code);
          else selectedCodes.delete(item.code);
          updateSelectedCount();
        });
        tdCheck.appendChild(cb);

        const tdCode = document.createElement("td");
        const strong = document.createElement("strong");
        strong.textContent = item.code || "";
        tdCode.appendChild(strong);

        const tdAsset = document.createElement("td");
        if (item.asset_name) {
          tdAsset.textContent = item.asset_location
            ? `${item.asset_name} · ${item.asset_location}`
            : item.asset_name;
        } else {
          tdAsset.className = "inline-settings__muted";
          tdAsset.textContent = "Not assigned";
        }

        const tdStatus = document.createElement("td");
        tdStatus.className = "inline-labels__col-status";
        const badge = document.createElement("span");
        const isUsed = item.status === "used";
        badge.className = `inline-labels__badge inline-labels__badge--${isUsed ? "used" : "unused"}`;
        badge.textContent = isUsed ? "Used" : "Unused";
        tdStatus.appendChild(badge);

        tr.appendChild(tdCheck);
        tr.appendChild(tdCode);
        tr.appendChild(tdAsset);
        tr.appendChild(tdStatus);
        tableBody.appendChild(tr);
      });
    };

    const setLabelsError = (msg) => {
      if (statusNoteEl) {
        statusNoteEl.textContent = msg || "";
      }
      if (!msg || !tableBody) return;
      tableBody.innerHTML = "";
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 4;
      td.className = "inline-settings__muted";
      td.textContent = msg;
      tr.appendChild(td);
      tableBody.appendChild(tr);
    };

    const loadLabelsPool = () => {
      if (!labelsDataUrl) return;
      const params = new URLSearchParams();
      params.set("filter", activeStatusFilter);
      const q = searchInput ? searchInput.value.trim() : "";
      if (q) params.set("q", q);
      if (rangeFrom && rangeFrom.value.trim()) params.set("from", rangeFrom.value.trim());
      if (rangeTo && rangeTo.value.trim()) params.set("to", rangeTo.value.trim());

      fetch(`${labelsDataUrl}?${params.toString()}`, { credentials: "same-origin" })
        .then(async (res) => {
          let data = null;
          try {
            data = await res.json();
          } catch (_) {
            data = null;
          }
          return { ok: res.ok, status: res.status, data };
        })
        .then(({ ok, data }) => {
          if (!data || !data.ok) {
            const errMsg = (data && (data.error || data.range_error)) || "Unable to load QR labels.";
            setLabelsError(errMsg);
            return;
          }
          canExportLabels = Boolean(data.can_export);
          if (unusedCountEl && typeof data.unused_count === "number") {
            unusedCountEl.textContent = data.unused_count.toLocaleString();
          }
          if (usedCountEl && typeof data.used_count === "number") {
            usedCountEl.textContent = data.used_count.toLocaleString();
          }
          if (rangeFrom && !rangeFrom.value.trim() && data.default_from) {
            rangeFrom.value = data.default_from;
          }
          if (rangeTo && !rangeTo.value.trim() && data.default_to) {
            rangeTo.value = data.default_to;
          }
          if (data.range_error) {
            setLabelsError(data.range_error);
            return;
          }
          if (!ok) {
            setLabelsError("Unable to load QR labels.");
            return;
          }
          setLabelsError("");
          renderLabelsRows(data.items || []);
        })
        .catch(() => {
          setLabelsError("Unable to load QR labels right now.");
        });
    };

    document.addEventListener("snapbox:inline-labels-open", loadLabelsPool);

    sourceBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        sourceBtns.forEach((b) => b.classList.remove("is-active"));
        btn.classList.add("is-active");
        activeSourceMode = btn.dataset.labelSource || "range";
        if (setupCard) {
          setupCard.dataset.sourceMode = activeSourceMode;
        }
      });
    });

    includeBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        btn.classList.toggle("is-active");
      });
    });

    statusFilterBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        statusFilterBtns.forEach((b) => b.classList.remove("is-active"));
        btn.classList.add("is-active");
        activeStatusFilter = btn.dataset.labelStatusFilter || "all";
        loadLabelsPool();
      });
    });

    if (searchInput) {
      searchInput.addEventListener("input", () => {
        window.clearTimeout(searchTimer);
        searchTimer = window.setTimeout(loadLabelsPool, 200);
      });
    }

    let rangeTimer = null;
    const scheduleRangeRefresh = () => {
      window.clearTimeout(rangeTimer);
      rangeTimer = window.setTimeout(loadLabelsPool, 250);
    };
    if (rangeFrom) {
      rangeFrom.addEventListener("input", scheduleRangeRefresh);
      rangeFrom.addEventListener("change", loadLabelsPool);
    }
    if (rangeTo) {
      rangeTo.addEventListener("input", scheduleRangeRefresh);
      rangeTo.addEventListener("change", loadLabelsPool);
    }

    if (previewBtn) {
      previewBtn.addEventListener("click", async () => {
        if (!canExportLabels) {
          window.alert("You need Inventory Manager or Assignment Officer permissions to export signed QR label PDFs.");
          return;
        }
        const includedStatuses = new Set(
          Array.from(includeBtns)
            .filter((b) => b.classList.contains("is-active"))
            .map((b) => b.dataset.includeToggle)
        );
        if (labelsPdfUrl) {
          const params = new URLSearchParams();
          params.set("mode", activeSourceMode);
          if (activeSourceMode === "selected") {
            if (!selectedCodes.size) {
              window.alert("Select at least one QR label from the table first.");
              return;
            }
            params.set("codes", Array.from(selectedCodes).join(","));
          } else {
            if (!includedStatuses.has("unused") && !includedStatuses.has("used")) {
              window.alert("Enable at least one Include filter (Unused or Used) before previewing the PDF.");
              return;
            }
            if (rangeFrom && rangeFrom.value.trim()) params.set("from", rangeFrom.value.trim());
            if (rangeTo && rangeTo.value.trim()) params.set("to", rangeTo.value.trim());
          }
          params.set("include_unused", includedStatuses.has("unused") ? "1" : "0");
          params.set("include_used", includedStatuses.has("used") ? "1" : "0");

          const pdfUrl = `${labelsPdfUrl}?${params.toString()}`;
          try {
            const checkRes = await fetch(`${pdfUrl}&summary=1`, {
              credentials: "same-origin",
            });
            const checkData = await checkRes.json().catch(() => null);
            if (!checkRes.ok || !checkData || !checkData.ok) {
              const errMsg =
                (checkData && checkData.error) ||
                "Unable to generate PDF preview for the selected labels.";
              setLabelsError(errMsg);
              window.alert(errMsg);
              return;
            }
          } catch (_) {
            window.alert("Unable to validate label range right now. Please try again.");
            return;
          }

          setLabelsError("");
          const popup = window.open(pdfUrl, "_blank", "noopener");
          if (!popup) {
            window.location.assign(pdfUrl);
          }
          return;
        }
        if (pdfModal && pdfGrid) {
          if (pdfMeta) pdfMeta.textContent = "PDF preview unavailable.";
          if (pdfSummary) pdfSummary.textContent = "";
          pdfModal.hidden = false;
        }
      });

      if (pdfModal) {
        pdfModal.querySelectorAll("[data-close-pdf-modal]").forEach((closer) => {
          closer.addEventListener("click", () => {
            pdfModal.hidden = true;
          });
        });
      }
      if (pdfPrintBtn) {
        pdfPrintBtn.addEventListener("click", () => window.print());
      }
    }
    if (statusNoteEl) updateSelectedCount();
  }

  /* ---------- 5. Export Reports: Column Chips, Date Range Picker & Export ---------- */
  const reportsPanel = document.getElementById("inline-reports-panel");
  if (reportsPanel) {
    reportsPanel.querySelectorAll("[data-report-col]").forEach((chip) => {
      chip.addEventListener("click", () => {
        chip.classList.toggle("is-active");
      });
    });

    const dateInput = document.getElementById("export_date_range");
    const dateTrigger = document.getElementById("export_date_trigger");
    const datePopover = document.getElementById("export_date_popover");
    const startInput = document.getElementById("export_date_start");
    const endInput = document.getElementById("export_date_end");
    const clearBtn = document.getElementById("export_date_clear");
    const applyBtn = document.getElementById("export_date_apply");
    const presetBtns = reportsPanel.querySelectorAll("[data-date-preset]");
    const exportSubmitBtn = reportsPanel.querySelector(".inline-reports__submit");

    const formatDisplayDate = (isoStr) => {
      if (!isoStr) return "";
      const [y, m, d] = isoStr.split("-").map(Number);
      const dt = new Date(y, m - 1, d);
      return dt.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
    };

    const toIsoDate = (dt) => {
      const y = dt.getFullYear();
      const m = String(dt.getMonth() + 1).padStart(2, "0");
      const d = String(dt.getDate()).padStart(2, "0");
      return `${y}-${m}-${d}`;
    };

    const syncDateDisplay = () => {
      if (!dateInput || !startInput || !endInput) return;
      if (startInput.value && endInput.value && startInput.value > endInput.value) {
        endInput.value = startInput.value;
      }
      if (startInput.value && endInput.value) {
        dateInput.value = `${formatDisplayDate(startInput.value)} – ${formatDisplayDate(endInput.value)}`;
      } else if (startInput.value) {
        dateInput.value = `From ${formatDisplayDate(startInput.value)}`;
      } else if (endInput.value) {
        dateInput.value = `Until ${formatDisplayDate(endInput.value)}`;
      } else {
        dateInput.value = "All dates";
      }
    };

    const toggleDatePopover = (forceOpen) => {
      if (!datePopover || !dateInput) return;
      const shouldOpen = typeof forceOpen === "boolean" ? forceOpen : datePopover.hidden;
      datePopover.hidden = !shouldOpen;
      dateInput.setAttribute("aria-expanded", String(shouldOpen));
    };

    if (dateInput && datePopover) {
      dateInput.addEventListener("click", () => toggleDatePopover());
      if (dateTrigger) {
        dateTrigger.addEventListener("click", () => toggleDatePopover());
      }

      document.addEventListener("click", (e) => {
        if (!datePopover.hidden && !e.target.closest(".inline-reports__date-field")) {
          toggleDatePopover(false);
        }
      });
    }

    presetBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        presetBtns.forEach((b) => b.classList.remove("is-active"));
        btn.classList.add("is-active");
        const today = new Date();
        let start = new Date(today);
        const preset = btn.dataset.datePreset;

        if (preset === "7d") {
          start.setDate(today.getDate() - 6);
        } else if (preset === "30d") {
          start.setDate(today.getDate() - 29);
        } else if (preset === "month") {
          start = new Date(today.getFullYear(), today.getMonth(), 1);
        } else if (preset === "ytd") {
          start = new Date(today.getFullYear(), 0, 1);
        }

        if (startInput) startInput.value = toIsoDate(start);
        if (endInput) endInput.value = toIsoDate(today);
        syncDateDisplay();
      });
    });

    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        presetBtns.forEach((b) => b.classList.remove("is-active"));
        if (startInput) startInput.value = "";
        if (endInput) endInput.value = "";
        syncDateDisplay();
        toggleDatePopover(false);
      });
    }

    if (applyBtn) {
      applyBtn.addEventListener("click", () => {
        syncDateDisplay();
        toggleDatePopover(false);
      });
    }

    if (exportSubmitBtn) {
      exportSubmitBtn.addEventListener("click", () => {
        const exportBaseUrl =
          reportsPanel.getAttribute("data-export-url") || "/assets/reports/export/";
        const sourceInput = reportsPanel.querySelector('input[name="export_source"]:checked');
        const source = sourceInput ? sourceInput.value : "assets";
        const selectedCols = Array.from(
          reportsPanel.querySelectorAll("[data-report-col].is-active")
        ).map((c) => c.textContent.trim());
        const locSelect = document.getElementById("export_location");
        const statusSelect = document.getElementById("export_status");
        const params = new URLSearchParams();
        params.set("source", source);
        if (selectedCols.length) params.set("cols", selectedCols.join(","));
        if (locSelect && locSelect.value && locSelect.value !== "all") {
          params.set("location", locSelect.value);
        }
        if (statusSelect && statusSelect.value && statusSelect.value !== "all") {
          params.set("status", statusSelect.value);
        }
        if (startInput && startInput.value) params.set("date_start", startInput.value);
        if (endInput && endInput.value) params.set("date_end", endInput.value);
        window.location.assign(`${exportBaseUrl}?${params.toString()}`);
      });
    }
  }

  /* ---------- 6. Manage Locations: Search, Add, Edit & Delete Modals ---------- */
  const locationsPanel = document.getElementById("inline-locations-panel");
  if (locationsPanel) {
    const locSearch = document.getElementById("inline-locations-search");
    const locTableBody = locationsPanel.querySelector("#inline-locations-table tbody");
    const locCountEl = document.getElementById("inline-locations-count");
    const addLocBtn = document.getElementById("inline-add-location-btn");

    const formModal = document.getElementById("inline-loc-form-modal");
    const modalTitle = document.getElementById("inline-loc-modal-title");
    const modalForm = document.getElementById("inline-loc-modal-form");
    const nameInput = document.getElementById("inline_loc_name_input");
    const descInput = document.getElementById("inline_loc_desc_input");

    const deleteModal = document.getElementById("inline-loc-delete-modal");
    const deleteTitle = document.getElementById("inline-loc-delete-title");
    const deleteDesc = document.getElementById("inline-loc-delete-desc");
    const confirmDeleteBtn = document.getElementById("inline-loc-confirm-delete");

    let editingRow = null;
    let deletingRow = null;

    const locationsApiUrl = locationsPanel.getAttribute("data-locations-url") || "/assets/locations/";

    const getCsrfToken = () => {
      try {
        const headers = JSON.parse(document.body.getAttribute("hx-headers") || "{}");
        return headers["X-CSRFToken"] || "";
      } catch (err) {
        return "";
      }
    };

    const locationRequest = (url, method, payload) => {
      const headers = {
        "X-CSRFToken": getCsrfToken(),
        "Accept": "application/json",
      };
      const options = { method, headers, credentials: "same-origin" };
      if (payload !== undefined) {
        headers["Content-Type"] = "application/json";
        options.body = JSON.stringify(payload);
      }
      return fetch(url, options).then((resp) =>
        resp.json().catch(() => ({})).then((data) => {
          if (!resp.ok) throw new Error(data.error || "Unable to save location change.");
          return data;
        })
      );
    };

    const formatAssetCount = (count) => {
      const n = Number(count || 0);
      return `${n} asset${n === 1 ? "" : "s"}`;
    };

    const updateLocationCount = () => {
      if (!locTableBody || !locCountEl) return;
      locCountEl.textContent = String(locTableBody.querySelectorAll("tr[data-location-id]").length);
    };

    const syncEmptyRow = () => {
      if (!locTableBody) return;
      const existingEmpty = locTableBody.querySelector("[data-inline-locations-empty]");
      const hasRows = locTableBody.querySelectorAll("tr[data-location-id]").length > 0;
      if (hasRows && existingEmpty) {
        existingEmpty.remove();
      } else if (!hasRows && !existingEmpty) {
        const tr = document.createElement("tr");
        tr.setAttribute("data-inline-locations-empty", "");
        tr.innerHTML = '<td colspan="4" class="inline-settings__muted">No locations recorded yet.</td>';
        locTableBody.appendChild(tr);
      }
    };

    const applyLocationRow = (tr, loc) => {
      const locName = loc.location_name || loc.name || "";
      const desc = loc.description || "";
      const assetsCount = Number(loc.asset_count != null ? loc.asset_count : (loc.count || 0));
      tr.dataset.locationId = String(loc.id);
      tr.dataset.detailUrl = loc.detail_url || `/assets/locations/${loc.id}/`;
      tr.dataset.name = locName;
      tr.dataset.desc = desc;
      tr.dataset.assets = String(assetsCount);
      tr.dataset.search = (loc.search || `${locName} ${desc}`).trim().toLowerCase();

      const titleEl = tr.querySelector(".inline-locations__title");
      const descEl = tr.querySelector(".inline-settings__muted");
      if (titleEl) titleEl.textContent = locName;
      if (descEl) descEl.textContent = desc || "—";
      if (tr.children[2]) tr.children[2].textContent = formatAssetCount(assetsCount);
      const editBtn = tr.querySelector("[data-edit-location]");
      const delBtn = tr.querySelector("[data-delete-location]");
      if (editBtn) editBtn.setAttribute("aria-label", `Edit ${locName}`);
      if (delBtn) delBtn.setAttribute("aria-label", `Delete ${locName}`);
    };

    const buildLocationRow = (loc) => {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>
          <div class="inline-locations__name-cell">
            <span class="inline-locations__pin" aria-hidden="true">
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                <path d="M12 21.5c-4.5-3.8-7.5-7.4-7.5-11.2a7.5 7.5 0 0 1 15 0c0 3.8-3 7.4-7.5 11.2z"/>
                <circle cx="12" cy="10.2" r="2.6"/>
              </svg>
            </span>
            <strong class="inline-locations__title"></strong>
          </div>
        </td>
        <td class="inline-settings__muted"></td>
        <td>0 assets</td>
        <td class="inline-locations__col-actions">
          <div class="inline-locations__actions">
            <button type="button" class="inline-locations__icon-btn" data-edit-location title="Edit location">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                <path d="M11 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2v-6"/>
                <path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/>
              </svg>
            </button>
            <button type="button" class="inline-locations__icon-btn" data-delete-location title="Delete location">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                <path d="M4 7h16"/>
                <path d="M9 7V4.5A1.5 1.5 0 0 1 10.5 3h3A1.5 1.5 0 0 1 15 4.5V7"/>
                <path d="M6.5 7l1 12.5A1.5 1.5 0 0 0 9 21h6a1.5 1.5 0 0 0 1.5-1.5L17.5 7"/>
                <line x1="10" y1="11" x2="10" y2="17"/>
                <line x1="14" y1="11" x2="14" y2="17"/>
              </svg>
            </button>
          </div>
        </td>
      `;
      applyLocationRow(tr, loc);
      return tr;
    };

    const closeLocationModals = () => {
      if (formModal) formModal.hidden = true;
      if (deleteModal) deleteModal.hidden = true;
      editingRow = null;
      deletingRow = null;
    };

    const openFormModal = (row = null) => {
      if (!formModal || !nameInput || !descInput) return;
      editingRow = row;

      if (row) {
        const currentName = row.dataset.name || row.querySelector(".inline-locations__title")?.textContent.trim() || "";
        const currentDesc = row.dataset.desc != null ? row.dataset.desc : "";
        if (modalTitle) modalTitle.textContent = "Edit location";
        nameInput.value = currentName;
        descInput.value = currentDesc;
      } else {
        if (modalTitle) modalTitle.textContent = "Add location";
        nameInput.value = "";
        descInput.value = "";
      }

      formModal.hidden = false;
      window.setTimeout(() => nameInput.focus(), 10);
    };

    const openDeleteModal = (row) => {
      if (!deleteModal || !row) return;
      deletingRow = row;

      const locName = row.dataset.name || row.querySelector(".inline-locations__title")?.textContent.trim() || "this location";
      const assetCount = parseInt(row.dataset.assets || row.children[2]?.textContent.trim() || "0", 10) || 0;

      if (deleteTitle) {
        deleteTitle.textContent = `Delete ${locName}?`;
      }
      if (deleteDesc) {
        deleteDesc.textContent =
          assetCount === 1
            ? "This removes the location. The 1 asset assigned to it will need a new location."
            : `This removes the location. The ${assetCount} assets assigned to it will need a new location.`;
      }

      deleteModal.hidden = false;
    };

    document.querySelectorAll("[data-close-loc-modal]").forEach((btn) => {
      btn.addEventListener("click", closeLocationModals);
    });

    if (locSearch && locTableBody) {
      locSearch.addEventListener("input", () => {
        const query = locSearch.value.trim().toLowerCase();
        locTableBody.querySelectorAll("tr[data-location-id]").forEach((row) => {
          const text = (row.dataset.search || row.textContent || "").toLowerCase();
          row.hidden = Boolean(query) && !text.includes(query);
        });
      });
    }

    if (addLocBtn) {
      addLocBtn.addEventListener("click", () => openFormModal(null));
    }

    if (locTableBody) {
      locTableBody.addEventListener("click", (e) => {
        const row = e.target.closest("tr[data-location-id]");
        if (!row) return;
        const editBtn = e.target.closest("[data-edit-location]");
        if (editBtn) {
          openFormModal(row);
          return;
        }

        const delBtn = e.target.closest("[data-delete-location]");
        if (delBtn) {
          openDeleteModal(row);
        }
      });
    }

    if (modalForm && locTableBody) {
      modalForm.addEventListener("submit", (e) => {
        e.preventDefault();
        const cleanName = nameInput.value.trim();
        if (!cleanName) return;
        const cleanDesc = descInput.value.trim();
        const isEdit = Boolean(editingRow && editingRow.dataset.detailUrl);
        const url = isEdit ? editingRow.dataset.detailUrl : locationsApiUrl;
        const method = isEdit ? "PATCH" : "POST";

        locationRequest(url, method, { location_name: cleanName, description: cleanDesc })
          .then((data) => {
            if (isEdit && editingRow) {
              applyLocationRow(editingRow, data.location);
            } else {
              const empty = locTableBody.querySelector("[data-inline-locations-empty]");
              if (empty) empty.remove();
              locTableBody.appendChild(buildLocationRow(data.location));
              updateLocationCount();
            }
            closeLocationModals();
          })
          .catch((err) => window.alert(err.message));
      });
    }

    if (confirmDeleteBtn) {
      confirmDeleteBtn.addEventListener("click", () => {
        if (!deletingRow || !deletingRow.dataset.detailUrl) {
          closeLocationModals();
          return;
        }
        const row = deletingRow;
        locationRequest(row.dataset.detailUrl, "DELETE")
          .then(() => {
            row.remove();
            syncEmptyRow();
            updateLocationCount();
            closeLocationModals();
          })
          .catch((err) => window.alert(err.message));
      });
    }
  }

  /* ---------- 8. Privacy Policy: Download Policy Text ---------- */
  const downloadPolicyBtn = document.getElementById("inline-download-policy-btn");
  if (downloadPolicyBtn) {
    downloadPolicyBtn.addEventListener("click", () => {
      const policyText = [
        "SNAPBOX PRIVACY POLICY (Version 1.0 · Effective November 12, 2026)",
        "Your workspace data stays focused on inventory operations.",
        "",
        "01. Information we collect: Account and profile details, asset records, custody assignments, audit events, device and sign-in information needed to operate and secure your workspace.",
        "02. How information is used: To provide inventory features, maintain an audit trail, deliver requested notifications, generate reports, and protect accounts from unauthorized access.",
        "03. Data sharing: Workspace information is not sold. Access is limited to authorized workspace members, administrators, and service providers required to operate SnapBOX.",
        "04. Retention and deletion: Records are retained while your workspace is active and according to your organization's audit requirements. Administrators can request account or workspace deletion.",
        "05. Your controls: You can update profile details and notification preferences. Contact a workspace administrator to change roles, access, or managed inventory records.",
        "06. Security: SnapBOX uses access controls, session monitoring, and activity logging to help protect your information. No system can guarantee absolute security.",
      ].join("\n");

      const blob = new Blob([policyText], { type: "text/plain;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "SnapBOX-Privacy-Policy-v1.0.txt";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    });
  }

  /* ---------- 9. Help Center: FAQ Search, Category Pills & Support Form ---------- */
  const helpPanel = document.getElementById("inline-help-panel");
  if (helpPanel) {
    const helpSearch = document.getElementById("inline-help-search");
    const helpTags = helpPanel.querySelectorAll("[data-help-tag]");
    const faqItems = helpPanel.querySelectorAll("#inline-help-faq-list .inline-help__faq");
    const helpCountEl = document.getElementById("inline-help-count");
    const contactForm = document.getElementById("inline-help-contact-form");
    const statusNote = document.getElementById("inline-help-status");

    let activeTag = "";

    const filterFaqs = () => {
      const query = (helpSearch ? helpSearch.value : "").trim().toLowerCase();
      let visibleCount = 0;

      faqItems.forEach((item) => {
        const tags = (item.dataset.tags || "").split(/\s+/);
        const matchesTag = !activeTag || tags.includes(activeTag);
        const matchesQuery = !query || (item.textContent || "").toLowerCase().includes(query);
        const isVisible = matchesTag && matchesQuery;
        item.hidden = !isVisible;
        if (isVisible) visibleCount += 1;
      });

      if (helpCountEl) helpCountEl.textContent = String(visibleCount);
    };

    helpTags.forEach((btn) => {
      btn.addEventListener("click", () => {
        const clickedTag = btn.dataset.helpTag || "";
        if (activeTag === clickedTag) {
          activeTag = "";
          btn.classList.remove("is-active");
        } else {
          activeTag = clickedTag;
          helpTags.forEach((b) => b.classList.remove("is-active"));
          btn.classList.add("is-active");
        }
        filterFaqs();
      });
    });

    if (helpSearch) {
      helpSearch.addEventListener("input", filterFaqs);
    }

    if (contactForm) {
      contactForm.addEventListener("submit", (e) => {
        e.preventDefault();
        contactForm.reset();
        if (statusNote) {
          statusNote.textContent = "Support request sent. We'll respond within one business day.";
        }
      });
    }
  }

  /* ---------- 10. Enter Admin Mode: 2-Step Verification Modal ---------- */
  const adminModal = document.getElementById("inline-admin-modal");
  if (adminModal) {
    const step1Form = document.getElementById("inline-admin-step-1");
    const step2Form = document.getElementById("inline-admin-step-2");
    const stepDot2 = document.getElementById("inline-admin-step-dot-2");
    const stepLine = document.getElementById("inline-admin-step-line");
    const passwordInput = document.getElementById("inline_admin_password");
    const codeInput = document.getElementById("inline_admin_code");
    const step1Error = document.getElementById("inline-admin-step1-error");
    const step2Error = document.getElementById("inline-admin-step2-error");
    const backBtn = document.getElementById("inline-admin-back-btn");

    const setAdminStep = (stepNum) => {
      const isStep2 = stepNum === 2;
      if (step1Form) step1Form.hidden = isStep2;
      if (step2Form) step2Form.hidden = !isStep2;
      if (stepDot2) stepDot2.classList.toggle("is-active", isStep2);
      if (stepLine) stepLine.classList.toggle("is-active", isStep2);
      if (step1Error) step1Error.hidden = true;
      if (step2Error) step2Error.hidden = true;

      window.setTimeout(() => {
        if (isStep2 && codeInput) {
          codeInput.focus();
        } else if (!isStep2 && passwordInput) {
          passwordInput.focus();
        }
      }, 10);
    };

    const openAdminModal = () => {
      if (step1Form) step1Form.reset();
      if (step2Form) step2Form.reset();
      setAdminStep(1);
      adminModal.hidden = false;
    };

    const closeAdminModal = () => {
      adminModal.hidden = true;
      if (step1Form) step1Form.reset();
      if (step2Form) step2Form.reset();
      setAdminStep(1);
    };

    document.addEventListener("click", (e) => {
      const adminTrigger = e.target.closest("[data-open-admin-modal]");
      if (adminTrigger) {
        e.preventDefault();
        openAdminModal();
        return;
      }

      if (e.target.closest("[data-close-admin-modal]")) {
        closeAdminModal();
      }
    });

    if (step1Form) {
      step1Form.addEventListener("submit", (e) => {
        e.preventDefault();
        const pwd = passwordInput ? passwordInput.value.trim() : "";
        if (!pwd) {
          if (step1Error) {
            step1Error.textContent = "Please enter your password.";
            step1Error.hidden = false;
          }
          return;
        }
        setAdminStep(2);
      });
    }

    if (backBtn) {
      backBtn.addEventListener("click", () => setAdminStep(1));
    }

    if (codeInput) {
      codeInput.addEventListener("input", () => {
        codeInput.value = codeInput.value.replace(/\D/g, "").slice(0, 6);
      });
    }

    if (step2Form) {
      step2Form.addEventListener("submit", (e) => {
        const code = codeInput ? codeInput.value.trim() : "";
        if (!/^\d{6}$/.test(code)) {
          e.preventDefault();
          if (step2Error) {
            step2Error.textContent = "Enter the 6-digit verification code sent to your email.";
            step2Error.hidden = false;
          }
          return;
        }

        const actionUrl = step2Form.getAttribute("action");
        if (!actionUrl || actionUrl === "#") {
          e.preventDefault();
          closeAdminModal();
        }
      });
    }
  }
})();