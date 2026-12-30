// Sign-in page: Frappe renders the app logo with no text alternative, so screen readers announce nothing.
document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll("img.app-logo:not([alt])").forEach(function (img) { img.setAttribute("alt", "LiveryOS"); });
});
