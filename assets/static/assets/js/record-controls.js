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
