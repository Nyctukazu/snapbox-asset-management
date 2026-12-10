// On desktop the menu is already the sidebar, so /menu/ has nothing to show: go Home.
(function () {
  var page = document.querySelector("[data-desktop-redirect]");
  if (page && window.matchMedia("(min-width: 1024px)").matches) {
    window.location.replace(page.dataset.desktopRedirect);
  }
})();
