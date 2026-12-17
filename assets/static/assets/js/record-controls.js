document.querySelectorAll(".inv-tools").forEach((toolbar) => {
  const disclosures = [...toolbar.querySelectorAll("details.inv-control")];

  disclosures.forEach((disclosure) => {
    disclosure.addEventListener("toggle", () => {
      if (!disclosure.open) return;
      disclosures.forEach((other) => {
        if (other !== disclosure) other.open = false;
      });
    });
  });

  document.addEventListener("click", (event) => {
    if (toolbar.contains(event.target)) return;
    disclosures.forEach((disclosure) => {
      disclosure.open = false;
    });
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const openDisclosure = disclosures.find((disclosure) => disclosure.open);
    if (!openDisclosure) return;
    openDisclosure.open = false;
    openDisclosure.querySelector("summary").focus();
  });
});

document.querySelectorAll("[data-view-toggle]").forEach((toggle) => {
  const list = document.getElementById(toggle.dataset.viewTarget);
  const buttons = [...toggle.querySelectorAll("[data-view-mode]")];
  if (!list || !buttons.length) return;

  const setView = (mode) => {
    if (mode !== "list" && mode !== "grid") return;
    list.classList.toggle("is-grid-view", mode === "grid");
    buttons.forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.viewMode === mode));
    });
  };

  const selected = buttons.find((button) => button.getAttribute("aria-pressed") === "true");
  setView(selected ? selected.dataset.viewMode : "list");

  toggle.addEventListener("click", (event) => {
    const button = event.target.closest("[data-view-mode]");
    if (button && toggle.contains(button)) setView(button.dataset.viewMode);
  });
});
