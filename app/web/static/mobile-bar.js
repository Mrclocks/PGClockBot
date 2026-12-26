/* The phone bar follows the size picked in System settings → «ظاهر و برند» at once, and goes back with it when the
   save is refused or undone (settings-autosave.js sends a change event for both). */
(function (root) {
  "use strict";

  const COMPACT = "compact";

  function applySize(dock, size) {
    if (dock) dock.classList.toggle("is-compact", size === COMPACT);
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { applySize };
    return;
  }

  root.document.addEventListener("change", (event) => {
    const picked = event.target;
    if (picked.matches("[data-bar-size]") && picked.checked) applySize(root.document.querySelector("[data-bottom-dock]"), picked.value);
  });
})(typeof window !== "undefined" ? window : globalThis);
