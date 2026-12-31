/* «⋯» of the page header (DESIGN_SYSTEM.md §7). On a phone, and beside an open card (side-card.js), the page's other actions are the rows of one window, opened
   like every window of the panel, with the dangerous ones as red buttons under them; on a desktop the same elements stand beside the title. An action
   that is alone never moves: it is a circle in the header itself. They are moved, never
   copied, so ids, forms and listeners stay single. */
(function (root) {
  "use strict";

  /** Where the actions belong after a layout change, or null when they are there already. */
  function nextHome(isShort, isInWindow) {
    if (isShort === isInWindow) return null;
    return isShort ? "window" : "header";
  }

  /** A dangerous action is a button of its own, or the button of a form. */
  function isDanger(item) {
    return [item].concat(Array.from(item.children)).some(function (el) { return el.classList.contains("btn-danger"); });
  }

  /** «⋯» holds a choice: one action needs no window. */
  function hasMenu(count) { return count > 1; }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { nextHome: nextHome, isDanger: isDanger, hasMenu: hasMenu };
  }
  if (typeof document === "undefined") return;

  function init() {
    var header = document.querySelector("[data-page-more]");
    var rows = document.querySelector("[data-page-more-rows]");
    var danger = document.querySelector("[data-page-more-danger]");
    // In the order of the header, which they go back to.
    var items = header ? Array.from(header.children) : [];
    if (!header || !rows || !root.matchMedia || !hasMenu(items.length)) return;
    var phone = root.matchMedia("(max-width: 900px) and (min-height: 501px)");
    var isInWindow = false;
    var isBeside = false, isWantedBeside = false;
    var menu = rows.closest(".ui-modal");

    function place() {
      var home = nextHome(phone.matches || isBeside, isInWindow);
      if (!home) return;
      isInWindow = home === "window";
      items.forEach(function (item) { (!isInWindow ? header : isDanger(item) ? danger : rows).appendChild(item); });
    }

    /** The list gives its width to a card, or takes it back. */
    function settle() {
      // «⋯» closes the card it is opened beside: its rows stay until the window is done with them.
      if (!isWantedBeside && isBeside && menu.classList.contains("open")) return;
      isBeside = isWantedBeside;
      header.parentNode.classList.toggle("is-short", isBeside);
      place();
    }
    root.panelPageHead = { stepAside: function (aside) {
      isWantedBeside = aside;
      // The window that replaces the card is open only once this tap is done.
      if (aside) settle(); else root.queueMicrotask(settle);
    } };
    new root.MutationObserver(settle).observe(menu, { attributes: true, attributeFilter: ["class"] });
    place();
    if (phone.addEventListener) phone.addEventListener("change", place);
    else if (phone.addListener) phone.addListener(place);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})(typeof window !== "undefined" ? window : this);
