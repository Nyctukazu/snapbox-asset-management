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

const desktopSplitPaneQuery = window.matchMedia("(hover: hover) and (pointer: fine)");

document.addEventListener("click", (event) => {
  if (
    event.defaultPrevented ||
    event.button !== 0 ||
    event.metaKey ||
    event.ctrlKey ||
    event.shiftKey ||
    event.altKey
  ) {
    return;
  }
  if (!desktopSplitPaneQuery.matches) return;
  const splitPane = document.querySelector(".inventory-details, .custodian-details");
  if (!splitPane || window.getComputedStyle(splitPane).display === "none") return;

  const card = event.target.closest("a[data-select-url]");
  if (!card) return;
  const selectUrl = card.getAttribute("data-select-url");
  if (!selectUrl) return;

  event.preventDefault();
  window.location.assign(selectUrl);
});
