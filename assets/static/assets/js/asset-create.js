(() => {
  const categoryDialog = document.getElementById("ae-category-dialog");
  const openCategoryDialogButton = document.getElementById("ae-open-category-dialog");
  const closeCategoryDialogButton = document.querySelector("[data-close-category-dialog]");

  if (categoryDialog) {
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

  const form = document.getElementById("asset-create-form");
  if (!form) return;

  const photoInput = form.querySelector("#id_photo");
  const photoPreview = form.querySelector("#ae-photo-preview");
  let photoUrl = null;

  photoInput?.addEventListener("change", () => {
    const file = photoInput.files?.[0];
    if (!file || !file.type.startsWith("image/")) return;

    if (photoUrl) URL.revokeObjectURL(photoUrl);
    photoUrl = URL.createObjectURL(file);
    const image = document.createElement("img");
    image.alt = "";
    image.src = photoUrl;
    photoPreview.replaceChildren(image);
  });

  const addButton = document.getElementById("ae-add-metadata");
  const metadataInput = form.querySelector("#id_metadata");
  const metadataRows = document.getElementById("ae-metadata-rows");
  if (!addButton || !metadataInput || !metadataRows) return;

  const addRow = (key = "", value = "") => {
    const row = document.createElement("div");
    row.className = "ae-metadata-row";

    const keyInput = document.createElement("input");
    keyInput.type = "text";
    keyInput.placeholder = "Key";
    keyInput.setAttribute("aria-label", "Metadata key");
    keyInput.value = key;
    keyInput.required = true;

    const valueInput = document.createElement("input");
    valueInput.type = "text";
    valueInput.placeholder = "Value";
    valueInput.setAttribute("aria-label", "Metadata value");
    valueInput.value = value;
    valueInput.required = true;

    const removeButton = document.createElement("button");
    removeButton.type = "button";
    removeButton.className = "ae-metadata-remove";
    removeButton.setAttribute("aria-label", "Remove metadata field");
    removeButton.textContent = "×";
    removeButton.addEventListener("click", () => row.remove());

    row.append(keyInput, valueInput, removeButton);
    metadataRows.append(row);
  };

  addButton.addEventListener("click", () => addRow());
  form.addEventListener("submit", (event) => {
    const metadata = Object.create(null);
    const keys = new Set();
    for (const row of metadataRows.querySelectorAll(".ae-metadata-row")) {
      const [keyInput, valueInput] = row.querySelectorAll("input");
      keyInput.setCustomValidity("");
      const key = keyInput.value.trim();
      if (!key) {
        keyInput.setCustomValidity("Enter a metadata key.");
        keyInput.reportValidity();
        event.preventDefault();
        return;
      }
      if (keys.has(key)) {
        keyInput.setCustomValidity("Metadata keys must be unique.");
        keyInput.reportValidity();
        event.preventDefault();
        return;
      }
      keys.add(key);
      metadata[key] = valueInput.value;
    }
    metadataInput.value = JSON.stringify(metadata);
  });

  try {
    const metadata = JSON.parse(metadataInput.value || "{}");
    if (metadata && typeof metadata === "object" && !Array.isArray(metadata)) {
      Object.entries(metadata).forEach(([key, value]) => addRow(key, String(value)));
    }
  } catch (error) {
    console.error("Could not load asset metadata.", error);
  }
})();
