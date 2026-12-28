/* On a wide screen the card of a list row stands beside the list, and the list stays in use (DESIGN_SYSTEM.md §5):
   ↑ and ↓ open the row above or below, Escape closes, and the address keeps the open item, so a refresh or a shared
   link opens it again. panel.js asks here when it opens and closes a window; on a narrower screen the card is the same
   window over the page. */
(function (root) {
  "use strict";

  var PARAM = "card";
  var WIDE = "(min-width: 1200px)";
  // Below this the list and the card together leave no room for the columns: the rows take their two-line form.
  var ROOMY = "(min-width: 1560px)";
  var ROW_CONTROLS = ".cell-name-link[data-row-card], .cell-name-link[data-modal-open=\"modal-user-card\"]";
  var USER_URL = /^\/users\/(\d+)\/card/;

  /** The name of a row in the address: a person by id, another row by its own key; "" when only its place tells it. */
  function keyOf(rowKey, loadUrl) {
    var user = USER_URL.exec(loadUrl || "");
    if (user) return "u" + user[1];
    return !rowKey || /:#\d+$/.test(rowKey) ? "" : rowKey;
  }

  /** ``href`` with the open item in it, or without one. */
  function addressWith(href, key) {
    var url = new URL(href);
    if (key) url.searchParams.set(PARAM, key);
    else url.searchParams.delete(PARAM);
    return url.pathname + url.search + url.hash;
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { keyOf: keyOf, addressWith: addressWith };
    return;
  }

  var doc = root.document;
  var wide = root.matchMedia(WIDE);
  var roomy = root.matchMedia(ROOMY);
  var current = null;

  function keyOfControl(control) {
    return keyOf(control.getAttribute("data-row-card"), control.getAttribute("data-modal-load"));
  }

  function writeAddress(key) {
    root.history.replaceState(root.history.state, "", addressWith(root.location.href, key));
  }

  function mark(control) {
    if (current) current.removeAttribute("aria-current");
    current = control;
    if (current) current.setAttribute("aria-current", "true");
  }

  function fitLists(isBeside) {
    doc.querySelectorAll("table.li-tap").forEach(function (table) { table.classList.toggle("is-narrow", isBeside && !roomy.matches); });
    if (root.panelPageHead) root.panelPageHead.stepAside(isBeside && !roomy.matches);
  }

  function isAnyBeside() { return Boolean(doc.querySelector(".ui-modal[data-beside]:is(.open, .is-waiting)")); }

  /** Decides where ``el``, opened with ``opener``, stands; true when it is beside the list. */
  function place(el, opener) {
    var inRow = opener && opener.closest && opener.matches(ROW_CONTROLS) && opener.closest("table.li-tap");
    var host = opener && opener.closest && opener.closest(".ui-modal[data-beside]");
    var isBeside = wide.matches && el.hasAttribute("data-window-card") && Boolean(host || (inRow && !opener.closest(".ui-modal")));
    // Already there: the next row fills it where it stands.
    var stays = isBeside && el.classList.contains("open") && el.hasAttribute("data-beside");
    el.toggleAttribute("data-beside", isBeside);
    el.querySelector(".ui-modal-panel").setAttribute("aria-modal", String(!isBeside));
    el.classList.toggle("is-swapped", stays);
    if (!isBeside || host) return isBeside;
    mark(opener);
    fitLists(true);
    writeAddress(keyOfControl(opener));
    return true;
  }

  /** ``el`` was closed; true when it stood beside the list. */
  function leave(el) {
    if (!el.hasAttribute("data-beside")) return false;
    el.removeAttribute("data-beside");
    el.classList.remove("is-swapped");
    el.querySelector(".ui-modal-panel").setAttribute("aria-modal", "true");
    // A card that was one step further gives its place back to the one under it.
    if (isAnyBeside()) return true;
    var control = current;
    mark(null);
    fitLists(false);
    writeAddress("");
    if (control && control.isConnected && doc.activeElement === doc.body) control.focus({ preventScroll: true });
    return true;
  }

  function step(direction) {
    var all = Array.prototype.filter.call(current.closest("table").querySelectorAll(ROW_CONTROLS), function (control) {
      return control.checkVisibility();
    });
    var next = all[all.indexOf(current) + direction];
    if (!next) return;
    next.focus({ preventScroll: true });
    next.closest("tr").scrollIntoView({ block: "nearest" });
    next.click();
  }

  doc.addEventListener("keydown", function (event) {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || !current) return;
    if (event.target.closest("input, textarea, select, [contenteditable], [role=listbox], [role=tablist], .ui-select, .row-actions-menu")) return;
    var top = root.topOpenModal();
    if (!top || !top.hasAttribute("data-beside") || !current.isConnected) return;
    event.preventDefault();
    step(event.key === "ArrowDown" ? 1 : -1);
  });

  // Too narrow for both: the card closes and the list is whole again.
  wide.addEventListener("change", function () {
    var beside = doc.querySelector(".ui-modal[data-beside].open .ui-modal-head [data-modal-close]");
    if (!wide.matches && beside) beside.click();
  });

  roomy.addEventListener("change", function () { fitLists(isAnyBeside()); });

  /** The item the address names, once. A page that comes back from a save opens its own windows (window-place.js). */
  function openNamed() {
    var key = new URL(root.location.href).searchParams.get(PARAM);
    if (!key) return;
    writeAddress("");
    if (root.panelPlace && root.panelPlace.isReturning) return;
    var control = Array.prototype.find.call(doc.querySelectorAll(ROW_CONTROLS), function (el) { return keyOfControl(el) === key; });
    if (!control) return;
    control.click();
    control.closest("tr").scrollIntoView({ block: "nearest" });
  }

  root.panelSideCard = { place: place, leave: leave };
  doc.addEventListener("DOMContentLoaded", openNamed);
})(typeof window !== "undefined" ? window : globalThis);
