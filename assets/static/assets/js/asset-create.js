(() => {
  window.SnapBoxInitAssetForm = (root = document) => {
    const scope = root && typeof root.querySelector === "function" ? root : document;
    const categoryDialog = scope.querySelector("#ae-category-dialog");
    const openCategoryDialogButton = scope.querySelector("#ae-open-category-dialog");
    const closeCategoryDialogButton = scope.querySelector("[data-close-category-dialog]");

    if (categoryDialog && categoryDialog.dataset.dialogBound !== "1") {
      categoryDialog.dataset.dialogBound = "1";
      if (openCategoryDialogButton) {
        openCategoryDialogButton.addEventListener("click", () => categoryDialog.showModal());
      }
      if (closeCategoryDialogButton) {
        closeCategoryDialogButton.addEventListener("click", () => categoryDialog.close());
      }
      categoryDialog.addEventListener("click", (event) => {
        if (event.target === categoryDialog) categoryDialog.close();
      });
      if (categoryDialog.hasAttribute("data-reopen")) {
        categoryDialog.showModal();
      }
    }

    const form =
      scope.querySelector("[data-asset-metadata-form]") ||
      scope.querySelector("#asset-create-form");
    if (!form || form.dataset.assetFormBound === "1") return;

    const addButton = scope.querySelector("#ae-add-metadata");
    const metadataInput = form.querySelector("#id_metadata");
    const metadataRows = scope.querySelector("#ae-metadata-rows");
    if (!addButton || !metadataInput || !metadataRows) return;

    form.dataset.assetFormBound = "1";

    const formatMetadataValue = (value) => {
      if (value === null || value === undefined) return "";
      if (typeof value === "object") return JSON.stringify(value);
      return String(value);
    };

    const clearRowValidity = () => {
      for (const input of metadataRows.querySelectorAll(".ae-metadata-row input")) {
        input.setCustomValidity("");
      }
    };

    const syncMetadata = () => {
      const metadata = Object.create(null);
      for (const row of metadataRows.querySelectorAll(".ae-metadata-row")) {
        const [keyInput, valueInput] = row.querySelectorAll("input");
        const key = keyInput.value.trim();
        const value = valueInput.value;
        if (!key && !value.trim()) continue;
        if (!key) continue;
        metadata[key] = value;
      }
      metadataInput.value = JSON.stringify(metadata);
    };

    const addRow = (key = "", value = "", { focus = false } = {}) => {
      const row = document.createElement("div");
      row.className = "ae-metadata-row";

      const keyInput = document.createElement("input");
      keyInput.type = "text";
      keyInput.placeholder = "Key";
      keyInput.setAttribute("aria-label", "Metadata key");
      keyInput.value = key;

      const valueInput = document.createElement("input");
      valueInput.type = "text";
      valueInput.placeholder = "Value";
      valueInput.setAttribute("aria-label", "Metadata value");
      valueInput.value = value;

      const onInput = () => {
        clearRowValidity();
        syncMetadata();
      };
      keyInput.addEventListener("input", onInput);
      valueInput.addEventListener("input", onInput);

      const removeButton = document.createElement("button");
      removeButton.type = "button";
      removeButton.className = "ae-metadata-remove";
      removeButton.setAttribute("aria-label", "Remove metadata field");
      removeButton.textContent = "×";
      removeButton.addEventListener("click", () => {
        row.remove();
        clearRowValidity();
        syncMetadata();
      });

      row.append(keyInput, valueInput, removeButton);
      metadataRows.append(row);
      if (focus) keyInput.focus();
    };

    addButton.addEventListener("click", () => addRow("", "", { focus: true }));
    form.addEventListener("submit", (event) => {
      clearRowValidity();
      const metadata = Object.create(null);
      const keys = new Set();
      for (const row of metadataRows.querySelectorAll(".ae-metadata-row")) {
        const [keyInput, valueInput] = row.querySelectorAll("input");
        const rawKey = keyInput.value.trim();
        const rawValue = valueInput.value;
        if (!rawKey && !rawValue.trim()) {
          continue;
        }
        if (!rawKey) {
          keyInput.setCustomValidity("Enter a metadata key.");
          keyInput.reportValidity();
          event.preventDefault();
          return;
        }
        if (keys.has(rawKey)) {
          keyInput.setCustomValidity("Metadata keys must be unique.");
          keyInput.reportValidity();
          event.preventDefault();
          return;
        }
        keys.add(rawKey);
        metadata[rawKey] = rawValue;
      }
      metadataInput.value = JSON.stringify(metadata);
    });

    try {
      const metadata = JSON.parse(metadataInput.value || "{}");
      if (metadata && typeof metadata === "object" && !Array.isArray(metadata)) {
        Object.entries(metadata).forEach(([key, value]) =>
          addRow(key, formatMetadataValue(value))
        );
      }
      syncMetadata();
    } catch (error) {
      console.error("Could not load asset metadata.", error);
    }
  };

  window.SnapBoxInitAssetForm(document);
})();
