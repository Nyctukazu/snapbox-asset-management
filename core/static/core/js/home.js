// Home: Recent / Audit activity toggle
(function () {
  var tabs = document.querySelectorAll(".segmented__btn");
  var desktopLayout = window.matchMedia("(hover: hover) and (pointer: fine)");

  function syncPanels() {
    var activeTab = document.querySelector(".segmented__btn.is-active");
    tabs.forEach(function (tab) {
      var panel = document.getElementById(tab.getAttribute("aria-controls"));
      panel.hidden = !desktopLayout.matches && tab !== activeTab;
    });
  }

  tabs.forEach(function (tab) {
    tab.addEventListener("click", function () {
      tabs.forEach(function (t) {
        var on = t === tab;
        t.classList.toggle("is-active", on);
        t.setAttribute("aria-selected", on ? "true" : "false");
      });
      syncPanels();
    });
  });

  desktopLayout.addEventListener("change", syncPanels);
  syncPanels();
})();