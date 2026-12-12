// On desktop the menu is already the sidebar, so /menu/ has nothing to show: go Home.
(function () {
  var page = document.querySelector("[data-desktop-redirect]");
  if (page && window.matchMedia("(hover: hover) and (pointer: fine)").matches) {
    window.location.replace(page.dataset.desktopRedirect);
  }
})();
