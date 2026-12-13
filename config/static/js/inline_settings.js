(() => {
  const root = document.getElementById("inline-settings-root");
  if (!root) return;

  const panels = root.querySelectorAll(".inline-settings-panel");
  const initials = root.dataset.userInitials || "LC";

  const showPanel = (targetId) => {
    panels.forEach((panel) => {
      panel.hidden = panel.id !== targetId;
    });
  };

  const hideAllPanels = () => {
    panels.forEach((panel) => {
      panel.hidden = true;
    });
  };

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

    const otherNav = e.target.closest(".user-menu__link:not([data-inline-panel-target]), .desktop-nav__tab");
    if (otherNav) {
      hideAllPanels();
    }
  });

  /* ---------- 1. Manage Profile: Avatar Preview & Remove ---------- */
  const fileInput = document.getElementById("inline_id_avatar");
  const removeInput = document.getElementById("inline_remove_avatar");
  const removeBtn = document.getElementById("inline-btn-remove-avatar");
  const preview = document.getElementById("inline-avatar-preview");

  if (fileInput && preview) {
    fileInput.addEventListener("change", () => {
      const file = fileInput.files && fileInput.files[0];
      if (!file) return;
      if (removeInput) removeInput.value = "0";

      const reader = new FileReader();
      reader.onload = (ev) => {
        preview.innerHTML = `<img src="${ev.target.result}" alt="Preview">`;
      };
      reader.readAsDataURL(file);
    });
  }

  if (removeBtn && preview) {
    removeBtn.addEventListener("click", () => {
      if (fileInput) fileInput.value = "";
      if (removeInput) removeInput.value = "1";
      preview.innerHTML = "";
      const span = document.createElement("span");
      span.textContent = initials;
      preview.appendChild(span);
    });
  }

 /* ---------- 4. Manage Labels: Range/Selected Toggle, Filtering & PDF Preview ---------- */
  const labelsPanel = document.getElementById("inline-labels-panel");
  if (labelsPanel) {
    const setupCard = document.getElementById("inline-labels-setup-card");
    const sourceBtns = labelsPanel.querySelectorAll("[data-label-source]");
    const rangeFrom = document.getElementById("inline_label_from");
    const rangeTo = document.getElementById("inline_label_to");
    const includeBtns = labelsPanel.querySelectorAll("[data-include-toggle]");
    const statusFilterBtns = labelsPanel.querySelectorAll("[data-label-status-filter]");
    const searchInput = document.getElementById("inline-labels-search");
    const labelRows = Array.from(labelsPanel.querySelectorAll("#inline-labels-table tbody tr"));
    const checkboxes = labelsPanel.querySelectorAll(".inline-labels__checkbox");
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

    const updateSelectedCount = () => {
      const count = Array.from(checkboxes).filter((cb) => cb.checked).length;
      selectedCountEls.forEach((el) => {
        if (el) el.textContent = String(count);
      });
    };

    const filterLabelRows = () => {
      const query = (searchInput ? searchInput.value : "").trim().toLowerCase();
      labelRows.forEach((row) => {
        const matchesStatus = activeStatusFilter === "all" || row.dataset.status === activeStatusFilter;
        const matchesQuery = !query || (row.dataset.search || "").includes(query);
        row.hidden = !(matchesStatus && matchesQuery);
      });
    };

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
        filterLabelRows();
      });
    });

    if (searchInput) {
      searchInput.addEventListener("input", filterLabelRows);
    }

    checkboxes.forEach((cb) => {
      cb.addEventListener("change", updateSelectedCount);
    });

    const buildRangeLabels = (fromVal, toVal) => {
      const startMatch = fromVal.trim().match(/^(.*?)(\d+)$/);
      const endMatch = toVal.trim().match(/^(.*?)(\d+)$/);
      if (!startMatch || !endMatch || startMatch[1] !== endMatch[1]) {
        return [{ code: fromVal.trim() || "SAM-00001", asset: "Unused label" }];
      }
      const prefix = startMatch[1];
      const padLen = startMatch[2].length;
      const startNum = parseInt(startMatch[2], 10);
      const endNum = Math.min(parseInt(endMatch[2], 10), startNum + 35);
      const items = [];
      for (let i = startNum; i <= endNum; i += 1) {
        items.push({
          code: `${prefix}${String(i).padStart(padLen, "0")}`,
          asset: "Unused label",
        });
      }
      return items;
    };

    if (previewBtn && pdfModal && pdfGrid) {
      previewBtn.addEventListener("click", () => {
        const includedStatuses = new Set(
          Array.from(includeBtns)
            .filter((b) => b.classList.contains("is-active"))
            .map((b) => b.dataset.includeToggle)
        );

        let items = [];
        if (activeSourceMode === "selected") {
          items = labelRows
            .filter((row) => {
              const cb = row.querySelector(".inline-labels__checkbox");
              const status = row.dataset.status || "unused";
              return cb && cb.checked && (includedStatuses.size === 0 || includedStatuses.has(status));
            })
            .map((row) => ({
              code: row.dataset.code || "SB-00000",
              asset: row.dataset.asset || "Not assigned",
            }));
          if (pdfSummary) pdfSummary.textContent = `Selected (${items.length})`;
        } else {
          const fromText = rangeFrom ? rangeFrom.value : "SAM-00001";
          const toText = rangeTo ? rangeTo.value : "SAM-00036";
          items = buildRangeLabels(fromText, toText);
          if (pdfSummary) pdfSummary.textContent = `${fromText} – ${toText}`;
        }

        if (pdfMeta) {
          pdfMeta.textContent = `${items.length} label${items.length === 1 ? "" : "s"} ready on A4 (210 × 297 mm)`;
        }

        pdfGrid.innerHTML = items.length
          ? items
              .map(
                (item) => `
              <div class="inline-pdf-sticker">
                <span class="inline-pdf-sticker__qr" aria-hidden="true">
                  <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                    <rect x="4" y="4" width="6.5" height="6.5" rx="1.2"/>
                    <rect x="13.5" y="4" width="6.5" height="6.5" rx="1.2"/>
                    <rect x="4" y="13.5" width="6.5" height="6.5" rx="1.2"/>
                    <path d="M13.5 13.5h3v3h-3z"/>
                    <line x1="20" y1="13.5" x2="20" y2="16.5"/>
                    <line x1="13.5" y1="20" x2="16.5" y2="20"/>
                    <circle cx="19.5" cy="19.5" r="1" fill="currentColor" stroke="none"/>
                  </svg>
                </span>
                <div>
                  <span class="inline-pdf-sticker__code">${item.code}</span>
                  <span class="inline-pdf-sticker__sub">${item.asset}</span>
                </div>
              </div>`
              )
              .join("")
          : `<p class="inline-settings__muted">No matching labels selected for the active Include filter.</p>`;

        pdfModal.hidden = false;
      });

      pdfModal.querySelectorAll("[data-close-pdf-modal]").forEach((closer) => {
        closer.addEventListener("click", () => {
          pdfModal.hidden = true;
        });
      });

      if (pdfPrintBtn) {
        pdfPrintBtn.addEventListener("click", () => window.print());
      }
    }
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
        const selectedCols = Array.from(reportsPanel.querySelectorAll("[data-report-col].is-active")).map((c) =>
          c.textContent.trim()
        );
        const cols = selectedCols.length ? selectedCols : ["Asset name", "Serial number", "Status"];
        const csvContent = `${cols.join(",")}\nLaptop,SN-2026-001,Available\nProjector,SN-2026-002,Checked Out`;
        const blob = new Blob([csvContent], { type: "text/csv;charset=utf-8;" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `SnapBOX-Report-${new Date().toISOString().slice(0, 10)}.csv`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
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

    const updateLocationCount = () => {
      if (!locTableBody || !locCountEl) return;
      locCountEl.textContent = String(locTableBody.querySelectorAll("tr").length);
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
        const currentName = row.querySelector(".inline-locations__title")?.textContent.trim() || "";
        const currentDesc = row.querySelector(".inline-settings__muted")?.textContent.trim() || "";
        if (modalTitle) modalTitle.textContent = "Edit location";
        nameInput.value = currentName;
        descInput.value = currentDesc === "—" ? "" : currentDesc;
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

      const locName = row.querySelector(".inline-locations__title")?.textContent.trim() || "this location";
      const assetsText = row.children[2]?.textContent.trim() || "0 assets";
      const assetCount = parseInt(assetsText, 10) || 0;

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
        locTableBody.querySelectorAll("tr").forEach((row) => {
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
        const editBtn = e.target.closest("[data-edit-location]");
        if (editBtn) {
          openFormModal(editBtn.closest("tr"));
          return;
        }

        const delBtn = e.target.closest("[data-delete-location]");
        if (delBtn) {
          openDeleteModal(delBtn.closest("tr"));
        }
      });
    }

    if (modalForm && locTableBody) {
      modalForm.addEventListener("submit", (e) => {
        e.preventDefault();
        const cleanName = nameInput.value.trim();
        if (!cleanName) return;
        const cleanDesc = descInput.value.trim() || "—";

        if (editingRow) {
          const titleEl = editingRow.querySelector(".inline-locations__title");
          const descEl = editingRow.querySelector(".inline-settings__muted");
          if (titleEl) titleEl.textContent = cleanName;
          if (descEl) descEl.textContent = cleanDesc;
          editingRow.dataset.search = `${cleanName} ${cleanDesc}`.toLowerCase();
        } else {
          const tr = document.createElement("tr");
          tr.dataset.search = `${cleanName} ${cleanDesc}`.toLowerCase();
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
                <button type="button" class="inline-locations__icon-btn" data-edit-location title="Rename location">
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
          tr.querySelector(".inline-locations__title").textContent = cleanName;
          tr.querySelector(".inline-settings__muted").textContent = cleanDesc;
          locTableBody.appendChild(tr);
          updateLocationCount();
        }

        closeLocationModals();
      });
    }

    if (confirmDeleteBtn) {
      confirmDeleteBtn.addEventListener("click", () => {
        if (deletingRow) {
          deletingRow.remove();
          updateLocationCount();
        }
        closeLocationModals();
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