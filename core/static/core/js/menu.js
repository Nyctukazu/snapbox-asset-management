(function () {
  if (window.__snapboxMenuInitialized) return;
  window.__snapboxMenuInitialized = true;

  var menuView = document.getElementById("mainMenuView");
  var profileView = document.getElementById("manageProfileView");
  var securityView = document.getElementById("securityView");
  var notificationsView = document.getElementById("notificationsView");
  var locationsView = document.getElementById("manageLocationsView");
  var categoriesView = document.getElementById("manageCategoriesView");
  var exportView = document.getElementById("exportReportsView");
  var labelsView = document.getElementById("manageLabelsView");
  var helpCenterView = document.getElementById("helpCenterView");
  var privacyPolicyView = document.getElementById("privacyPolicyView");
  var aboutUsView = document.getElementById("aboutUsView");

  var subviews = [
    profileView,
    securityView,
    notificationsView,
    locationsView,
    categoriesView,
    exportView,
    labelsView,
    helpCenterView,
    privacyPolicyView,
    aboutUsView,
  ].filter(Boolean);

  var sheetBackdrop = document.getElementById("sheetBackdrop");
  var exportQrSheet = document.getElementById("exportQrSheet");
  var editLocationSheet = document.getElementById("editLocationSheet");
  var deleteLocationSheet = document.getElementById("deleteLocationSheet");
  var sheets = [exportQrSheet, editLocationSheet, deleteLocationSheet].filter(Boolean);

  var activeLocationRow = null;

  function openSheet(sheetEl) {
    if (!sheetEl) return;
    sheets.forEach(function (s) {
      s.hidden = s !== sheetEl;
    });
    if (sheetBackdrop) sheetBackdrop.hidden = false;
  }

  function closeAllSheets() {
    sheets.forEach(function (s) {
      s.hidden = true;
    });
    if (sheetBackdrop) sheetBackdrop.hidden = true;
    activeLocationRow = null;
  }

  document.querySelectorAll("[data-close-sheet]").forEach(function (btn) {
    btn.addEventListener("click", closeAllSheets);
  });

  if (sheetBackdrop) {
    sheetBackdrop.addEventListener("click", closeAllSheets);
  }

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") closeAllSheets();
  });

  if (
    menuView &&
    menuView.dataset.desktopRedirect &&
    window.location.hash !== "#manage-labels" &&
    document.documentElement.dataset.clientShell !== "mobile"
  ) {
    var targetUrl = menuView.dataset.desktopRedirect;
    var isDesktopPointer = window.matchMedia("(hover: hover) and (pointer: fine)").matches;
    if (targetUrl && isDesktopPointer && window.location.pathname !== targetUrl) {
      window.location.replace(targetUrl);
    }
  }

  function openSubview(targetOrId) {
    var currentMenuView = document.getElementById("mainMenuView");
    var targetView =
      typeof targetOrId === "string"
        ? document.getElementById(targetOrId)
        : targetOrId;
    if (!currentMenuView || !targetView) return false;
    closeAllSheets();
    currentMenuView.hidden = true;
    document.querySelectorAll(".subview-page").forEach(function (view) {
      view.hidden = view !== targetView;
    });
    if (targetView.id === "manageLabelsView") {
      document.dispatchEvent(new CustomEvent("snapbox:menu-labels-open"));
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
    return true;
  }

  function showMenuView() {
    var currentMenuView = document.getElementById("mainMenuView");
    if (!currentMenuView) return;
    closeAllSheets();
    var subviewSlot = document.getElementById("mobile-menu-subview-slot");
    if (subviewSlot) {
      subviewSlot.innerHTML = "";
    }
    document.querySelectorAll(".subview-page").forEach(function (view) {
      view.hidden = true;
    });
    currentMenuView.hidden = false;
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  document.addEventListener("htmx:afterSwap", function (event) {
    var target = event.detail && event.detail.target;
    if (!target || target.id !== "mobile-menu-subview-slot") return;
    var injected = target.querySelector(".subview-page");
    var currentMenuView = document.getElementById("mainMenuView");
    if (injected && currentMenuView) {
      currentMenuView.hidden = true;
      injected.hidden = false;
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  });

  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-back-to-menu]")) {
      event.preventDefault();
      showMenuView();
      return;
    }

    var link = event.target.closest(".menu-page__link");
    if (!link) return;
    // Let HTMX lazy-load mobile Account & Support subviews when hx-get is wired.
    if (link.hasAttribute("hx-get")) return;

    var label = link.querySelector(".menu-page__label");
    var text = label ? label.textContent.trim().toLowerCase() : "";
    var href = (link.getAttribute("href") || "").toLowerCase();

    if (text === "manage profile" || href.indexOf("profile") !== -1) {
      event.preventDefault();
      openSubview("manageProfileView");
    } else if (
      text === "password & security" ||
      text === "security" ||
      href.indexOf("security") !== -1
    ) {
      event.preventDefault();
      openSubview("securityView");
    } else if (text === "notifications" || href.indexOf("notifications") !== -1) {
      event.preventDefault();
      openSubview("notificationsView");
    } else if (
      text === "manage locations" ||
      text === "locations" ||
      href.indexOf("location") !== -1
    ) {
      event.preventDefault();
      openSubview("manageLocationsView");
    } else if (
      text === "manage categories" ||
      text === "categories" ||
      href.indexOf("category") !== -1
    ) {
      event.preventDefault();
      openSubview("manageCategoriesView");
    } else if (
      text === "export reports" ||
      text === "export" ||
      href.indexOf("export") !== -1
    ) {
      event.preventDefault();
      openSubview("exportReportsView");
    } else if (
      text === "manage labels" ||
      text === "labels" ||
      href.indexOf("label") !== -1
    ) {
      event.preventDefault();
      openSubview("manageLabelsView");
    } else if (
      text === "help center" ||
      text === "help" ||
      href.indexOf("help") !== -1
    ) {
      event.preventDefault();
      openSubview("helpCenterView");
    } else if (
      text === "privacy policy" ||
      text === "privacy" ||
      href.indexOf("privacy") !== -1
    ) {
      event.preventDefault();
      openSubview("privacyPolicyView");
    } else if (
      text === "about us" ||
      text === "about" ||
      href.indexOf("about") !== -1
    ) {
      event.preventDefault();
      openSubview("aboutUsView");
    } 
  });

  document.addEventListener("change", function (event) {
    var toggle = event.target.closest(".notif-switch__input");
    if (!toggle) return;
    var stateLabel = toggle.closest(".notif-switch")?.querySelector(".notif-switch__state");
    if (stateLabel) {
      stateLabel.textContent = toggle.checked ? "On" : "Off";
    }
  });

  /* ---- Profile photo preview & camera capture handled by photo_picker.js ---- */

  /* ---- Manage Locations interactions & bottom sheets ---- */
  var locationsList = document.getElementById("locationsList");
  var locationSearchInput = document.getElementById("locationSearchInput");
  var locationsCountLabel = document.getElementById("locationsCountLabel");
  var addLocationBtn = document.getElementById("addLocationBtn");
  var editLocationSheetTitle = document.getElementById("editLocationSheetTitle");
  var editLocationForm = document.getElementById("editLocationForm");
  var editLocationNameInput = document.getElementById("editLocationNameInput");
  var editLocationDescInput = document.getElementById("editLocationDescInput");
  var deleteLocationSheetTitle = document.getElementById("deleteLocationSheetTitle");
  var deleteLocationSheetDesc = document.getElementById("deleteLocationSheetDesc");
  var confirmDeleteLocationBtn = document.getElementById("confirmDeleteLocationBtn");
  var locationsApiUrl = locationsView
    ? (locationsView.getAttribute("data-locations-url") || "/assets/locations/")
    : "/assets/locations/";

  function locationRequest(url, method, payload) {
    var headers = {
      "X-CSRFToken": getCsrfToken(),
      "Accept": "application/json",
    };
    var options = {
      method: method,
      headers: headers,
      credentials: "same-origin",
    };
    if (payload !== undefined) {
      headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(payload);
    }
    return fetch(url, options).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (data) {
        if (!resp.ok) {
          throw new Error(data.error || "Unable to save location change.");
        }
        return data;
      });
    });
  }

  function updateLocationsCount() {
    if (!locationsList || !locationsCountLabel) return;
    var total = locationsList.querySelectorAll(".location-row[data-location-id]").length;
    locationsCountLabel.textContent = "LOCATIONS (" + total + ")";
  }

  function syncLocationsEmptyState() {
    if (!locationsList) return;
    var existingEmpty = locationsList.querySelector("[data-locations-empty]");
    var hasRows = locationsList.querySelectorAll(".location-row[data-location-id]").length > 0;
    if (hasRows && existingEmpty) {
      existingEmpty.remove();
    } else if (!hasRows && !existingEmpty) {
      var li = document.createElement("li");
      li.className = "location-row";
      li.setAttribute("data-locations-empty", "");
      li.innerHTML =
        '<span class="location-row__info">' +
          '<span class="location-row__name">No locations recorded yet</span>' +
          '<span class="location-row__meta">0 assets</span>' +
        "</span>";
      locationsList.appendChild(li);
    }
  }

  function filterLocations() {
    if (!locationsList || !locationSearchInput) return;
    var query = locationSearchInput.value.trim().toLowerCase();
    locationsList.querySelectorAll(".location-row[data-location-id]").forEach(function (row) {
      var hay = ((row.dataset.name || "") + " " + (row.dataset.desc || "")).toLowerCase();
      row.hidden = query !== "" && hay.indexOf(query) === -1;
    });
  }

  function applyLocationToRow(li, loc) {
    var locName = loc.location_name || loc.name || "";
    var desc = loc.description || "";
    var assetsCount = Number(loc.asset_count != null ? loc.asset_count : (loc.count || 0));
    li.dataset.locationId = String(loc.id);
    li.dataset.detailUrl = loc.detail_url || ("/assets/locations/" + loc.id + "/");
    li.dataset.name = locName;
    li.dataset.desc = desc;
    li.dataset.assets = String(assetsCount);

    var info = li.querySelector(".location-row__info");
    if (info) {
      var nameEl = info.querySelector(".location-row__name");
      if (nameEl) nameEl.textContent = locName;
      var descEl = info.querySelector(".location-row__desc");
      if (desc) {
        if (!descEl) {
          descEl = document.createElement("span");
          descEl.className = "location-row__desc";
          info.insertBefore(descEl, info.querySelector(".location-row__meta"));
        }
        descEl.textContent = desc;
      } else if (descEl) {
        descEl.remove();
      }
      var metaEl = info.querySelector(".location-row__meta");
      if (metaEl) metaEl.textContent = formatAssetCount(assetsCount);
    }
    var editBtn = li.querySelector("[data-edit-location]");
    var delBtn = li.querySelector("[data-delete-location]");
    if (editBtn) editBtn.setAttribute("aria-label", "Edit " + locName);
    if (delBtn) delBtn.setAttribute("aria-label", "Delete " + locName);
  }

  function buildLocationRow(loc) {
    var li = document.createElement("li");
    li.className = "location-row";
    li.innerHTML =
      '<span class="subview-page__icon" aria-hidden="true">' +
        '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
          '<path d="M12 21s7-6.2 7-11.5a7 7 0 1 0-14 0C5 14.8 12 21 12 21z"></path>' +
          '<circle cx="12" cy="9.5" r="2.5"></circle>' +
        "</svg>" +
      "</span>" +
      '<span class="location-row__info">' +
        '<span class="location-row__name"></span>' +
        '<span class="location-row__meta"></span>' +
      "</span>" +
      '<div class="location-row__actions">' +
        '<button type="button" class="location-row__btn location-row__btn--edit" data-edit-location title="Edit">' +
          '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
            '<path d="M11 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2v-6"></path>' +
            '<path d="M18.5 2.5a2.1 2.1 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"></path>' +
          "</svg>" +
        "</button>" +
        '<button type="button" class="location-row__btn location-row__btn--delete" data-delete-location title="Delete">' +
          '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
            '<polyline points="3 6 5 6 21 6"></polyline>' +
            '<path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path>' +
            '<line x1="10" y1="11" x2="10" y2="17"></line>' +
            '<line x1="14" y1="11" x2="14" y2="17"></line>' +
          "</svg>" +
        "</button>" +
      "</div>";
    applyLocationToRow(li, loc);
    return li;
  }

  if (locationSearchInput) {
    locationSearchInput.addEventListener("input", filterLocations);
  }

  if (addLocationBtn && locationsList) {
    addLocationBtn.addEventListener("click", function () {
      activeLocationRow = null;
      if (editLocationSheetTitle) editLocationSheetTitle.textContent = "Add location";
      if (editLocationNameInput) editLocationNameInput.value = "";
      if (editLocationDescInput) editLocationDescInput.value = "";
      openSheet(editLocationSheet);
      if (editLocationNameInput) window.setTimeout(function () { editLocationNameInput.focus(); }, 10);
    });
  }

  if (locationsList) {
    locationsList.addEventListener("click", function (event) {
      var editBtn = event.target.closest("[data-edit-location]");
      var deleteBtn = event.target.closest("[data-delete-location]");
      var row = event.target.closest(".location-row[data-location-id]");
      if (!row) return;

      if (editBtn) {
        activeLocationRow = row;
        if (editLocationSheetTitle) editLocationSheetTitle.textContent = "Edit location";
        if (editLocationNameInput) editLocationNameInput.value = row.dataset.name || "";
        if (editLocationDescInput) editLocationDescInput.value = row.dataset.desc || "";
        openSheet(editLocationSheet);
      } else if (deleteBtn) {
        activeLocationRow = row;
        var locName = row.dataset.name || "Location";
        var assetCount = parseInt(row.dataset.assets || "0", 10);
        if (deleteLocationSheetTitle) {
          deleteLocationSheetTitle.textContent = "Delete " + locName + "?";
        }
        if (deleteLocationSheetDesc) {
          deleteLocationSheetDesc.textContent =
            assetCount === 1
              ? "This removes the location. The 1 asset assigned to it will need a new location."
              : "This removes the location. The " + assetCount + " assets assigned to it will need a new location.";
        }
        openSheet(deleteLocationSheet);
      }
    });
  }

  if (editLocationForm) {
    editLocationForm.addEventListener("submit", function (event) {
      event.preventDefault();
      if (!editLocationNameInput) return;
      var updatedName = editLocationNameInput.value.trim();
      if (!updatedName) return;
      var updatedDesc = editLocationDescInput ? editLocationDescInput.value.trim() : "";

      var isEdit = Boolean(activeLocationRow && activeLocationRow.dataset.detailUrl);
      var url = isEdit ? activeLocationRow.dataset.detailUrl : locationsApiUrl;
      var method = isEdit ? "PATCH" : "POST";

      locationRequest(url, method, { location_name: updatedName, description: updatedDesc })
        .then(function (data) {
          var loc = data.location;
          if (isEdit && activeLocationRow) {
            applyLocationToRow(activeLocationRow, loc);
          } else if (locationsList) {
            syncLocationsEmptyState();
            locationsList.appendChild(buildLocationRow(loc));
            syncLocationsEmptyState();
            updateLocationsCount();
          }
          filterLocations();
          closeAllSheets();
        })
        .catch(function (err) {
          window.alert(err.message);
        });
    });
  }

  if (confirmDeleteLocationBtn) {
    confirmDeleteLocationBtn.addEventListener("click", function () {
      if (!activeLocationRow || !activeLocationRow.dataset.detailUrl) {
        closeAllSheets();
        return;
      }
      var row = activeLocationRow;
      locationRequest(row.dataset.detailUrl, "DELETE")
        .then(function () {
          row.remove();
          syncLocationsEmptyState();
          updateLocationsCount();
          closeAllSheets();
        })
        .catch(function (err) {
          window.alert(err.message);
        });
    });
  }

  /* ---- Manage Categories (DB-backed) ---- */
  var categoriesList = document.getElementById("categoriesList");
  var categorySearchInput = document.getElementById("categorySearchInput");
  var categoriesCountLabel = document.getElementById("categoriesCountLabel");
  var addCategoryBtn = document.getElementById("addCategoryBtn");
  var categoryRowTemplate = document.getElementById("categoryRowTemplate");
  var categoriesApiUrl = categoriesView ? (categoriesView.getAttribute("data-categories-url") || "/assets/categories/") : "/assets/categories/";

  function getCsrfToken() {
    try {
      var headers = JSON.parse(document.body.getAttribute("hx-headers") || "{}");
      return headers["X-CSRFToken"] || "";
    } catch (err) {
      return "";
    }
  }

  function formatAssetCount(count) {
    var n = Number(count || 0);
    return n + " asset" + (n === 1 ? "" : "s");
  }

  function updateCategoriesCount() {
    if (!categoriesList || !categoriesCountLabel) return;
    var total = categoriesList.querySelectorAll(".category-row").length;
    categoriesCountLabel.textContent = "CATEGORIES (" + total + ")";
  }

  function syncCategoriesEmptyState() {
    if (!categoriesList) return;
    var existingEmpty = categoriesList.querySelector("[data-categories-empty]");
    var hasRows = categoriesList.querySelectorAll(".category-row").length > 0;
    if (hasRows && existingEmpty) {
      existingEmpty.remove();
    } else if (!hasRows && !existingEmpty) {
      var li = document.createElement("li");
      li.className = "category-row--empty";
      li.setAttribute("data-categories-empty", "");
      li.innerHTML =
        '<span class="category-row__info">' +
        '<span class="category-row__name">No categories yet</span>' +
        '<span class="category-row__description category-row__description--empty">Tap Add category to create your first category.</span>' +
        "</span>";
      categoriesList.appendChild(li);
    }
  }

  function filterCategories() {
    if (!categoriesList || !categorySearchInput) return;
    var query = categorySearchInput.value.trim().toLowerCase();
    categoriesList.querySelectorAll(".category-row").forEach(function (row) {
      var searchText = ((row.dataset.name || "") + " " + (row.dataset.desc || "")).toLowerCase();
      row.hidden = query !== "" && searchText.indexOf(query) === -1;
    });
  }

  function applyCategoryToRow(row, cat) {
    row.dataset.categoryId = String(cat.id);
    row.dataset.detailUrl = cat.detail_url || ("/assets/categories/" + cat.id + "/");
    row.dataset.name = cat.name;
    row.dataset.desc = cat.description || "";
    row.dataset.assets = String(cat.asset_count || 0);
    row.querySelector(".category-row__name").textContent = cat.name;
    var description = row.querySelector(".category-row__description");
    description.textContent = cat.description || "No description";
    description.classList.toggle("category-row__description--empty", !cat.description);
    row.querySelector(".category-row__meta").textContent = formatAssetCount(cat.asset_count);
    var editBtn = row.querySelector("[data-edit-category]");
    var delBtn = row.querySelector("[data-delete-category]");
    if (editBtn) editBtn.setAttribute("aria-label", "Edit " + cat.name);
    if (delBtn) delBtn.setAttribute("aria-label", "Delete " + cat.name);
  }

  function buildCategoryRow(cat) {
    if (!categoriesList) return null;
    var row = null;
    if (categoryRowTemplate && categoryRowTemplate.content) {
      row = categoryRowTemplate.content.firstElementChild.cloneNode(true);
    } else {
      var existing = categoriesList.querySelector(".category-row");
      if (existing) row = existing.cloneNode(true);
    }
    if (!row) return null;
    applyCategoryToRow(row, cat);
    return row;
  }

  function categoryRequest(url, method, payload) {
    var headers = {
      "X-CSRFToken": getCsrfToken(),
      "Accept": "application/json",
    };
    var options = {
      method: method,
      headers: headers,
      credentials: "same-origin",
    };
    if (payload !== undefined) {
      headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(payload);
    }
    return fetch(url, options).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (data) {
        if (!resp.ok) {
          throw new Error(data.error || "Unable to save category change.");
        }
        return data;
      });
    });
  }

  if (categorySearchInput) {
    categorySearchInput.addEventListener("input", filterCategories);
  }

  if (addCategoryBtn && categoriesList) {
    addCategoryBtn.addEventListener("click", function () {
      var newName = window.prompt("Enter new category name:");
      if (!newName || !newName.trim()) return;
      var newDesc = window.prompt("Enter category description (optional):");
      if (newDesc === null) return;
      categoryRequest(categoriesApiUrl, "POST", {
        name: newName.trim(),
        description: newDesc.trim(),
      })
        .then(function (data) {
          var row = buildCategoryRow(data.category);
          if (!row) return;
          categoriesList.appendChild(row);
          syncCategoriesEmptyState();
          updateCategoriesCount();
          filterCategories();
        })
        .catch(function (err) {
          window.alert(err.message);
        });
    });
  }

  if (categoriesList) {
    categoriesList.addEventListener("click", function (event) {
      var editBtn = event.target.closest("[data-edit-category]");
      var deleteBtn = event.target.closest("[data-delete-category]");
      var row = event.target.closest(".category-row");
      if (!row) return;

      var detailUrl = row.dataset.detailUrl;
      if (!detailUrl) return;

      if (editBtn) {
        var currentName = row.dataset.name || "";
        var updatedName = window.prompt("Category name:", currentName);
        if (!updatedName || !updatedName.trim()) return;
        var updatedDesc = window.prompt("Category description (optional):", row.dataset.desc || "");
        if (updatedDesc === null) return;

        categoryRequest(detailUrl, "PATCH", {
          name: updatedName.trim(),
          description: updatedDesc.trim(),
        })
          .then(function (data) {
            applyCategoryToRow(row, data.category);
            filterCategories();
          })
          .catch(function (err) {
            window.alert(err.message);
          });
      } else if (deleteBtn) {
        var categoryName = row.dataset.name || "Category";
        var assetsCount = parseInt(row.dataset.assets || "0", 10);
        if (assetsCount > 0) {
          window.alert(
            "Cannot delete " + categoryName + " because " + formatAssetCount(assetsCount) + " still use it."
          );
          return;
        }
        if (!window.confirm("Delete " + categoryName + "?")) return;
        categoryRequest(detailUrl, "DELETE")
          .then(function () {
            row.remove();
            syncCategoriesEmptyState();
            updateCategoriesCount();
          })
          .catch(function (err) {
            window.alert(err.message);
          });
      }
    });
  }

  /* ---- Export Reports interactions & date range ---- */
  var exportForm = document.getElementById("exportReportsForm");
  var exportDateFrom = document.getElementById("exportDateFrom");
  var exportDateTo = document.getElementById("exportDateTo");

  if (exportDateFrom && exportDateTo) {
    exportDateFrom.addEventListener("change", function () {
      if (exportDateFrom.value && exportDateTo.value && exportDateFrom.value > exportDateTo.value) {
        exportDateTo.value = exportDateFrom.value;
      }
    });
    exportDateTo.addEventListener("change", function () {
      if (exportDateFrom.value && exportDateTo.value && exportDateTo.value < exportDateFrom.value) {
        exportDateFrom.value = exportDateTo.value;
      }
    });
  }

  if (exportForm) {
    exportForm.querySelectorAll(".export-radio-card").forEach(function (card) {
      card.addEventListener("click", function () {
        exportForm.querySelectorAll(".export-radio-card").forEach(function (c) {
          c.classList.remove("is-selected");
        });
        card.classList.add("is-selected");
        var input = card.querySelector(".export-radio-card__input");
        if (input) input.checked = true;
      });
    });

    exportForm.querySelectorAll(".export-chip").forEach(function (chip) {
      chip.addEventListener("click", function () {
        var active = chip.classList.toggle("is-active");
        chip.setAttribute("aria-pressed", active ? "true" : "false");
      });
    });

    exportForm.addEventListener("submit", function (event) {
      event.preventDefault();
      var selectedType = exportForm.querySelector('input[name="export_type"]:checked')?.value || "assets";
      var cols = Array.from(exportForm.querySelectorAll(".export-chip.is-active")).map(function (c) {
        return c.textContent.trim();
      });
      var loc = document.getElementById("exportLocationSelect")?.value || "all";
      var status = document.getElementById("exportStatusSelect")?.value || "all";
      var fromDate = exportDateFrom ? exportDateFrom.value : "";
      var toDate = exportDateTo ? exportDateTo.value : "";
      var params = new URLSearchParams();
      params.set("source", selectedType);
      if (cols.length) params.set("cols", cols.join(","));
      if (loc && loc !== "all") params.set("location", loc);
      if (status && status !== "all") params.set("status", status);
      if (fromDate) params.set("date_start", fromDate);
      if (toDate) params.set("date_end", toDate);
      window.location.assign("/assets/reports/export/?" + params.toString());
    });
  }

  /* ---- Manage Labels interactions & Export QR labels sheet ---- */
  var labelsViewEl = document.getElementById("manageLabelsView");
  if (labelsViewEl) {
    var dataUrl = labelsViewEl.dataset.labelsDataUrl || "/assets/labels/data/";
    var pdfUrl = labelsViewEl.dataset.labelsPdfUrl || "/assets/labels/pdf/";
    var unusedCountEl = document.getElementById("unusedQrCount");
    var usedCountEl = document.getElementById("usedQrCount");
    var modeButtons = labelsViewEl.querySelectorAll(".labels-mode-btn");
    var rangePanel = document.getElementById("labelRangePanel");
    var fromInput = document.getElementById("labelFromInput");
    var toInput = document.getElementById("labelToInput");
    var selectedModeBtn = document.getElementById("selectedModeBtn");
    var includeGroup = document.getElementById("labelIncludeGroup");
    var statusFilterGroup = document.getElementById("labelStatusFilterGroup");
    var labelSearchInput = document.getElementById("labelSearchInput");
    var labelsStatusBanner = document.getElementById("labelsStatusBanner");
    var qrLabelsList = document.getElementById("qrLabelsList");
    var qrLabelsHeading = document.getElementById("qrLabelsHeading");
    var previewPdfBtn = document.getElementById("previewPdfBtn");
    var downloadPdfBtn = document.getElementById("downloadPdfBtn");
    var generatePdfBtn = document.getElementById("generatePdfBtn");
    var downloadSheetPdfBtn = document.getElementById("downloadSheetPdfBtn");
    var exportQrSheetSummary = document.getElementById("exportQrSheetSummary");

    var currentMode = "range";
    var currentStatusFilter = "all";
    var selectedCodes = new Set();
    var hasSeededRange = false;
    var labelsFetchTimer = null;
    var labelsRequestSeq = 0;

    function setLabelsBanner(message, isError) {
      if (!labelsStatusBanner) return;
      if (!message) {
        labelsStatusBanner.textContent = "";
        labelsStatusBanner.hidden = true;
        labelsStatusBanner.classList.remove("is-error");
        labelsStatusBanner.setAttribute("role", "status");
        return;
      }
      labelsStatusBanner.textContent = (isError ? "Error: " : "") + message;
      labelsStatusBanner.hidden = false;
      labelsStatusBanner.classList.toggle("is-error", Boolean(isError));
      labelsStatusBanner.setAttribute("role", isError ? "alert" : "status");
    }

    function getIncludeFlags() {
      var includeUnused = true;
      var includeUsed = false;
      if (includeGroup) {
        var unusedPill = includeGroup.querySelector('[data-include="unused"]');
        var usedPill = includeGroup.querySelector('[data-include="used"]');
        includeUnused = Boolean(unusedPill && unusedPill.classList.contains("is-active"));
        includeUsed = Boolean(usedPill && usedPill.classList.contains("is-active"));
      }
      return { unused: includeUnused, used: includeUsed };
    }

    function syncSelectedCount() {
      var count = selectedCodes.size;
      if (selectedModeBtn) {
        selectedModeBtn.textContent = "Selected (" + count + ")";
      }
      if (qrLabelsHeading) {
        qrLabelsHeading.textContent = "QR LABELS · " + count + " SELECTED";
      }
    }

    function buildExportQuery(extraParams) {
      var params = new URLSearchParams();
      params.set("mode", currentMode);
      if (currentMode === "range") {
        if (fromInput && fromInput.value.trim()) params.set("from", fromInput.value.trim().toUpperCase());
        if (toInput && toInput.value.trim()) params.set("to", toInput.value.trim().toUpperCase());
        var flags = getIncludeFlags();
        params.set("include_unused", flags.unused ? "1" : "0");
        params.set("include_used", flags.used ? "1" : "0");
      } else {
        Array.from(selectedCodes).forEach(function (code) {
          params.append("codes", code);
        });
      }
      if (extraParams) {
        Object.keys(extraParams).forEach(function (k) {
          params.set(k, extraParams[k]);
        });
      }
      return params;
    }

    function renderLabelRows(items, emptyMessage) {
      if (!qrLabelsList) return;
      qrLabelsList.setAttribute("aria-busy", "false");
      qrLabelsList.innerHTML = "";

      var visibleItems = (items || []).filter(function (item) {
        return currentMode !== "selected" || selectedCodes.has(item.code);
      });

      if (currentMode === "selected" && selectedCodes.size > 0) {
        var present = new Set(visibleItems.map(function (i) { return i.code; }));
        selectedCodes.forEach(function (code) {
          if (!present.has(code)) {
            visibleItems.push({
              code: code,
              status: "unused",
              label_kind: "batch",
              meta: "",
              search_text: code,
            });
          }
        });
      }

      if (!visibleItems.length) {
        var emptyLi = document.createElement("li");
        emptyLi.className = "qr-label-row qr-label-row--empty";
        var infoSpan = document.createElement("span");
        infoSpan.className = "qr-label-row__info";
        var metaSpan = document.createElement("span");
        metaSpan.className = "qr-label-row__meta";
        metaSpan.textContent = emptyMessage || (
          currentMode === "selected"
            ? "No labels selected yet. Switch to By range or check labels to select them."
            : "No QR labels match the current filter."
        );
        infoSpan.appendChild(metaSpan);
        emptyLi.appendChild(infoSpan);
        qrLabelsList.appendChild(emptyLi);
        return;
      }

      visibleItems.forEach(function (item) {
        var li = document.createElement("li");
        li.className = "qr-label-row";
        li.dataset.code = item.code;
        li.dataset.status = item.status;
        li.dataset.labelKind = item.label_kind || "batch";
        li.dataset.search = item.search_text || item.code;

        var labelWrap = document.createElement("label");
        labelWrap.className = "qr-label-row__check-wrap";
        var cb = document.createElement("input");
        cb.type = "checkbox";
        cb.className = "qr-label-row__checkbox";
        cb.value = item.code;
        cb.checked = selectedCodes.has(item.code);
        cb.setAttribute("aria-label", "Select " + item.code);
        var box = document.createElement("span");
        box.className = "qr-label-row__box";
        box.setAttribute("aria-hidden", "true");
        labelWrap.appendChild(cb);
        labelWrap.appendChild(box);

        var qrIcon = document.createElement("span");
        qrIcon.className = "qr-label-row__qr";
        qrIcon.setAttribute("aria-hidden", "true");
        qrIcon.innerHTML =
          '<svg width="34" height="34" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">' +
            '<rect x="3" y="3" width="7" height="7" rx="1.5"></rect>' +
            '<rect x="14" y="3" width="7" height="7" rx="1.5"></rect>' +
            '<rect x="3" y="14" width="7" height="7" rx="1.5"></rect>' +
            '<rect x="14" y="14" width="3" height="3"></rect>' +
            '<line x1="20" y1="14" x2="20" y2="17"></line>' +
            '<line x1="14" y1="20" x2="20" y2="20"></line>' +
          "</svg>";

        var info = document.createElement("span");
        info.className = "qr-label-row__info";
        var codeSpan = document.createElement("span");
        codeSpan.className = "qr-label-row__code";
        codeSpan.textContent = item.code;
        info.appendChild(codeSpan);
        if (item.meta) {
          var metaEl = document.createElement("span");
          metaEl.className = "qr-label-row__meta";
          metaEl.textContent = item.meta;
          info.appendChild(metaEl);
        }

        var badge = document.createElement("span");
        badge.className = "qr-badge qr-badge--" + (item.status === "used" ? "used" : "unused");
        badge.textContent = item.status === "used" ? "Used" : "Unused";

        li.appendChild(labelWrap);
        li.appendChild(qrIcon);
        li.appendChild(info);
        li.appendChild(badge);
        qrLabelsList.appendChild(li);
      });
    }

    function fetchLabelsPool() {
      var seq = ++labelsRequestSeq;
      if (qrLabelsList) qrLabelsList.setAttribute("aria-busy", "true");

      var params = new URLSearchParams();
      params.set("filter", currentStatusFilter);
      if (labelSearchInput && labelSearchInput.value.trim()) {
        params.set("q", labelSearchInput.value.trim());
      }
      if (currentMode === "range" && hasSeededRange && fromInput && toInput) {
        var f = fromInput.value.trim().toUpperCase();
        var t = toInput.value.trim().toUpperCase();
        if (f && t) {
          params.set("from", f);
          params.set("to", t);
        }
      }

      fetch(dataUrl + "?" + params.toString(), {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      })
        .then(function (resp) {
          return resp.json().then(function (body) {
            return { ok: resp.ok, body: body };
          });
        })
        .then(function (result) {
          if (seq !== labelsRequestSeq) return;
          if (!result.ok || !result.body.ok) {
            setLabelsBanner(result.body.error || "Unable to load QR labels.", true);
            renderLabelRows([], result.body.error || "Unable to load QR labels.");
            return;
          }
          var data = result.body;
          if (unusedCountEl) unusedCountEl.textContent = String(data.unused_count);
          if (usedCountEl) usedCountEl.textContent = String(data.used_count);

          if (!hasSeededRange) {
            hasSeededRange = true;
            if (fromInput && !fromInput.value.trim()) fromInput.value = data.default_from || "MNL-00001";
            if (toInput && !toInput.value.trim()) toInput.value = data.default_to || "MNL-00036";
          }

          if (data.can_export === false) {
            if (previewPdfBtn) previewPdfBtn.disabled = true;
            if (downloadPdfBtn) downloadPdfBtn.disabled = true;
            setLabelsBanner("View-only account: PDF label export requires Inventory Manager or Assignment Officer role.", false);
          } else if (data.range_error) {
            setLabelsBanner(data.range_error, true);
          } else {
            setLabelsBanner("", false);
          }

          renderLabelRows(data.items, data.range_error || "");
          syncSelectedCount();
        })
        .catch(function () {
          if (seq !== labelsRequestSeq) return;
          setLabelsBanner("Network error while loading QR label pools.", true);
          renderLabelRows([], "Network error while loading QR label pools.");
        });
    }

    function scheduleFetchLabelsPool() {
      window.clearTimeout(labelsFetchTimer);
      labelsFetchTimer = window.setTimeout(fetchLabelsPool, 180);
    }

    function openPdf(download) {
      var params = buildExportQuery({ download: download ? "1" : "0" });
      var url = pdfUrl + "?" + params.toString();
      if (download) {
        window.location.href = url;
      } else {
        window.open(url, "_blank", "noopener");
      }
    }

    function requestExportSummaryAndRun(openSheetAfter, downloadImmediately) {
      var params = buildExportQuery({ summary: "1" });
      setLabelsBanner("Checking labels for A4 PDF export…", false);
      fetch(pdfUrl + "?" + params.toString(), {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      })
        .then(function (resp) {
          return resp.json().then(function (body) {
            return { ok: resp.ok, body: body };
          });
        })
        .then(function (result) {
          if (!result.ok || !result.body.ok) {
            setLabelsBanner(result.body.error || "Unable to generate QR label PDF.", true);
            return;
          }
          var info = result.body;
          var summaryText =
            info.count +
            " label" + (info.count === 1 ? "" : "s") +
            " (" + info.first_code + (info.count > 1 ? " to " + info.last_code : "") + ") · " +
            info.pages + " A4 page" + (info.pages === 1 ? "" : "s") +
            " (36/page, 30mm × 40mm)";
          setLabelsBanner(summaryText, false);
          if (exportQrSheetSummary) exportQrSheetSummary.textContent = summaryText;
          if (downloadImmediately) {
            openPdf(true);
          } else if (openSheetAfter && exportQrSheet) {
            openSheet(exportQrSheet);
          } else {
            openPdf(false);
          }
        })
        .catch(function () {
          setLabelsBanner("Network error while preparing PDF export.", true);
        });
    }

    modeButtons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        currentMode = btn.dataset.mode || "range";
        modeButtons.forEach(function (b) {
          var active = b === btn;
          b.classList.toggle("is-active", active);
          b.setAttribute("aria-selected", active ? "true" : "false");
        });
        if (rangePanel) {
          rangePanel.hidden = currentMode === "selected";
        }
        fetchLabelsPool();
      });
    });

    if (includeGroup) {
      includeGroup.querySelectorAll(".labels-pill").forEach(function (pill) {
        pill.addEventListener("click", function () {
          var active = pill.classList.toggle("is-active");
          pill.setAttribute("aria-pressed", active ? "true" : "false");
          setLabelsBanner("", false);
        });
      });
    }

    if (statusFilterGroup) {
      statusFilterGroup.querySelectorAll(".labels-filter-pill").forEach(function (pill) {
        pill.addEventListener("click", function () {
          currentStatusFilter = pill.dataset.filter || "all";
          statusFilterGroup.querySelectorAll(".labels-filter-pill").forEach(function (p) {
            var active = p === pill;
            p.classList.toggle("is-active", active);
            p.setAttribute("aria-pressed", active ? "true" : "false");
          });
          fetchLabelsPool();
        });
      });
    }

    if (fromInput) fromInput.addEventListener("input", scheduleFetchLabelsPool);
    if (toInput) toInput.addEventListener("input", scheduleFetchLabelsPool);
    if (labelSearchInput) labelSearchInput.addEventListener("input", scheduleFetchLabelsPool);

    if (qrLabelsList) {
      qrLabelsList.addEventListener("change", function (event) {
        var cb = event.target.closest(".qr-label-row__checkbox");
        if (!cb) return;
        var code = cb.value || cb.closest(".qr-label-row")?.dataset.code || "";
        if (!code) return;
        if (cb.checked) {
          selectedCodes.add(code);
        } else {
          selectedCodes.delete(code);
        }
        syncSelectedCount();
        if (currentMode === "selected") {
          fetchLabelsPool();
        }
      });
    }

    if (previewPdfBtn) {
      previewPdfBtn.addEventListener("click", function () {
        requestExportSummaryAndRun(true, false);
      });
    }

    if (downloadPdfBtn) {
      downloadPdfBtn.addEventListener("click", function () {
        requestExportSummaryAndRun(false, true);
      });
    }

    if (generatePdfBtn) {
      generatePdfBtn.addEventListener("click", function () {
        openPdf(false);
        closeAllSheets();
      });
    }

    if (downloadSheetPdfBtn) {
      downloadSheetPdfBtn.addEventListener("click", function () {
        openPdf(true);
        closeAllSheets();
      });
    }

    syncSelectedCount();
    // Lazy-load label pool only when Manage Labels is explicitly opened (never eagerly on /menu/).
    var labelsPoolLoaded = false;
    document.addEventListener("snapbox:menu-labels-open", function () {
      if (labelsPoolLoaded) return;
      labelsPoolLoaded = true;
      fetchLabelsPool();
    });

    if (window.location.hash === "#manage-labels") {
      openSubview(labelsViewEl);
    }
  }

  /* ---- Help Center interactions (delegated so lazy-loaded mobile subviews work) ---- */
  document.addEventListener("input", function (event) {
    var inputEl = event.target && event.target.closest ? event.target.closest("#helpSearchInput") : null;
    if (!inputEl) return;
    var topicsList = document.getElementById("helpTopicsList");
    if (!topicsList) return;
    var q = inputEl.value.trim().toLowerCase();
    topicsList.querySelectorAll(".help-topic-row").forEach(function (row) {
      var title = (row.dataset.title || "").toLowerCase();
      row.hidden = q !== "" && title.indexOf(q) === -1;
    });
  });

  document.addEventListener("click", function (event) {
    var topicLink = event.target && event.target.closest ? event.target.closest("#helpTopicsList [data-help-topic]") : null;
    if (topicLink) {
      event.preventDefault();
      var topic = topicLink.getAttribute("data-help-topic") || "Help Topic";
      window.alert(topic + "\n\nNeed direct assistance? Contact support@snapbox.app.");
      return;
    }

    var reportLink = event.target && event.target.closest ? event.target.closest("#reportProblemLink") : null;
    if (reportLink) {
      event.preventDefault();
      window.location.href =
        "mailto:support@snapbox.app?subject=" + encodeURIComponent("SnapBox Problem Report");
    }
  });

  /* ---- Admin Mode Step 1 & Step 2 interactions ---- */
  var stepBar1 = document.getElementById("adminStepBar1");
  var stepBar2 = document.getElementById("adminStepBar2");
  var stepLabel = document.getElementById("adminStepLabel");
  var step1Panel = document.getElementById("adminStep1Panel");
  var step2Panel = document.getElementById("adminStep2Panel");
  var passwordForm = document.getElementById("adminPasswordForm");
  var passwordInput = document.getElementById("adminPasswordInput");
  var togglePwBtn = document.getElementById("toggleAdminPwBtn");
  var passwordError = document.getElementById("adminPasswordError");
  var otpForm = document.getElementById("adminOtpForm");
  var otpBoxes = Array.from(document.querySelectorAll("#adminOtpGroup .otp-box"));
  var backToStep1Btn = document.getElementById("adminBackToStep1Btn");
  var resendContainer = document.getElementById("adminResendText");
  var otpError = document.getElementById("adminOtpError");

  var countdownTimer = null;
  var remainingSeconds = 45;

  function formatCountdown(sec) {
    var mins = Math.floor(sec / 60);
    var rem = sec % 60;
    return mins + ":" + (rem < 10 ? "0" : "") + rem;
  }

  function renderCountdown() {
    if (!resendContainer) return;
    if (remainingSeconds > 0) {
      resendContainer.innerHTML =
        'Resend code in <span id="adminCountdown">' + formatCountdown(remainingSeconds) + "</span>";
    } else {
      resendContainer.innerHTML =
        '<button type="button" class="admin-auth__resend-btn" id="resendAdminOtpBtn">Resend code</button>';
      var resendBtn = document.getElementById("resendAdminOtpBtn");
      if (resendBtn) {
        resendBtn.addEventListener("click", function () {
          startCountdown(45);
        });
      }
    }
  }

  function startCountdown(seconds) {
    if (countdownTimer) {
      clearInterval(countdownTimer);
      countdownTimer = null;
    }
    remainingSeconds = seconds;
    renderCountdown();
    countdownTimer = setInterval(function () {
      remainingSeconds -= 1;
      if (remainingSeconds <= 0) {
        remainingSeconds = 0;
        clearInterval(countdownTimer);
        countdownTimer = null;
      }
      renderCountdown();
    }, 1000);
  }

  function goToAdminStep(stepNum) {
    var isStep2 = stepNum === 2;
    if (stepLabel) stepLabel.textContent = isStep2 ? "STEP 2 OF 2" : "STEP 1 OF 2";
    if (stepBar1) stepBar1.classList.toggle("is-active", !isStep2);
    if (stepBar2) stepBar2.classList.toggle("is-active", isStep2);
    if (step1Panel) step1Panel.hidden = isStep2;
    if (step2Panel) step2Panel.hidden = !isStep2;
    if (passwordError) passwordError.hidden = true;
    if (otpError) otpError.hidden = true;

    if (isStep2) {
      startCountdown(45);
      var firstEmpty = otpBoxes.find(function (b) {
        return !b.value.trim();
      });
      var targetBox = firstEmpty || otpBoxes[0];
      otpBoxes.forEach(function (b) {
        b.classList.toggle("is-focused", b === targetBox);
      });
      if (targetBox) targetBox.focus();
    } else if (countdownTimer) {
      clearInterval(countdownTimer);
      countdownTimer = null;
    }
  }

  window.resetAdminModeFlow = function () {
    if (passwordInput) {
      passwordInput.type = "password";
      passwordInput.value = "••••••••";
    }
    if (togglePwBtn) togglePwBtn.setAttribute("aria-pressed", "false");
    goToAdminStep(1);
  };

  if (togglePwBtn && passwordInput) {
    togglePwBtn.addEventListener("click", function () {
      var show = passwordInput.type === "password";
      passwordInput.type = show ? "text" : "password";
      togglePwBtn.setAttribute("aria-pressed", show ? "true" : "false");
    });
  }

  if (passwordForm && passwordInput) {
    passwordForm.addEventListener("submit", function (event) {
      event.preventDefault();
      var val = passwordInput.value.trim();
      if (!val) {
        if (passwordError) passwordError.hidden = false;
        passwordInput.focus();
        return;
      }
      if (passwordError) passwordError.hidden = true;
      goToAdminStep(2);
    });
  }

  if (backToStep1Btn) {
    backToStep1Btn.addEventListener("click", function () {
      goToAdminStep(1);
    });
  }

  otpBoxes.forEach(function (box, idx) {
    box.addEventListener("focus", function () {
      otpBoxes.forEach(function (b) {
        b.classList.toggle("is-focused", b === box);
      });
    });

    box.addEventListener("input", function () {
      box.value = box.value.replace(/\D/g, "").slice(0, 1);
      if (otpError) otpError.hidden = true;
      if (box.value && idx < otpBoxes.length - 1) {
        otpBoxes[idx + 1].focus();
      }
    });

    box.addEventListener("keydown", function (event) {
      if (event.key === "Backspace" && !box.value && idx > 0) {
        otpBoxes[idx - 1].value = "";
        otpBoxes[idx - 1].focus();
      }
    });
  });

  if (otpForm) {
    otpForm.addEventListener("submit", function (event) {
      event.preventDefault();
      var code = otpBoxes
        .map(function (b) {
          return b.value.trim();
        })
        .join("");
      if (code.length < 6) {
        if (otpError) otpError.hidden = false;
        return;
      }
      if (otpError) otpError.hidden = true;
      window.alert("Admin mode verified with code: " + code);
      showMenuView();
    });
  }
})();