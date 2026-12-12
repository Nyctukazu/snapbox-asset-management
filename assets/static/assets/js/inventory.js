// Inventory page: chip feedback + keep the active chip in view. Everything else is HTMX.
(() => {
  const bar = document.querySelector(".inv-filters");
  if (!bar) return;

  const reveal = (smooth) => {
    const chip = bar.querySelector(".is-active");
    if (!chip) return;
    const left = chip.offsetLeft - (bar.clientWidth - chip.offsetWidth) / 2;
    bar.scrollTo({ left: Math.max(0, left), behavior: smooth ? "smooth" : "auto" });
  };

  const setActive = (chip) => {
    bar.querySelectorAll(".inv-filter").forEach((c) => {
      const on = c === chip;
      c.classList.toggle("is-active", on);
      if (on) c.setAttribute("aria-current", "true");
      else c.removeAttribute("aria-current");
    });
  };

  reveal(false);

  // Highlight instantly on tap instead of waiting for the server round trip.
  bar.addEventListener("click", (e) => {
    const chip = e.target.closest(".inv-filter");
    if (!chip) return;
    setActive(chip);
    reveal(true);
  });

  // Back/forward restores a different filter: resync the chips with the URL.
  window.addEventListener("popstate", () => {
    const activeStatus = new URLSearchParams(location.search).get("status") || "all";
    const chip = [...bar.querySelectorAll(".inv-filter")].find((item) => {
      return new URL(item.href, location.origin).searchParams.get("status") === activeStatus;
    }) || bar.querySelector(".inv-filter");
    setActive(chip);
    reveal(false);
  });
})();