/* The edit window of a person (_edit_window.html): the same one on every page whose lists open the user card. Its body
   is loaded by table-list.js; here its controls are set up, and a page opened with ``?edit=`` starts with it open. */
(function (root) {
  'use strict';
  var doc = root.document;

  doc.addEventListener('panel:fragment-loaded', function (event) {
    if (!event.target.closest('.ui-modal[data-window-card]')) return;
    if (typeof root.enhanceAllSelects === 'function') root.enhanceAllSelects(event.target);
    doc.dispatchEvent(new CustomEvent('panel:dom-ready', { detail: { root: event.target } }));
  });

  // The message is shown once: a refresh must not repeat it. ``edit`` stays until the window is closed.
  function dropMessage() {
    var url = new URL(root.location.href);
    ['ok', 'err', '_'].forEach(function (key) { url.searchParams.delete(key); });
    root.history.replaceState(root.history.state, '', url.pathname + url.search + url.hash);
  }

  doc.addEventListener('DOMContentLoaded', function () {
    var opener = doc.querySelector('[data-edit-window-start]');
    if (!opener) return;
    opener.click();
    dropMessage();
  });
})(window);
