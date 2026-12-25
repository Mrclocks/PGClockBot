/* «⋯» of the page header (DESIGN_SYSTEM.md §7). On a phone the page's other actions are the rows of one window, opened
   like every window of the panel; on a desktop the same elements stand beside the title. They are moved, never
   copied, so ids, forms and listeners stay single. */
(function (root) {
  "use strict";

  /** Where the actions belong after a layout change, or null when they are there already. */
  function nextHome(isPhone, isInWindow) {
    if (isPhone === isInWindow) return null;
    return isPhone ? "window" : "header";
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { nextHome: nextHome };
  }
  if (typeof document === "undefined") return;

  function init() {
    var header = document.querySelector("[data-page-more]");
    var rows = document.querySelector("[data-page-more-rows]");
    if (!header || !rows || !root.matchMedia) return;
    var phone = root.matchMedia("(max-width: 900px) and (min-height: 501px)");
    var isInWindow = false;

    function place() {
      var home = nextHome(phone.matches, isInWindow);
      if (!home) return;
      var from = home === "window" ? header : rows;
      var to = home === "window" ? rows : header;
      while (from.firstChild) to.appendChild(from.firstChild);
      isInWindow = home === "window";
    }

    place();
    if (phone.addEventListener) phone.addEventListener("change", place);
    else if (phone.addListener) phone.addListener(place);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})(typeof window !== "undefined" ? window : this);
