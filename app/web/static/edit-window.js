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

  /* The risk tag is saved by its tap (settings-autosave.js), so the page is not drawn again: the same word is changed in the
     person's windows and in their row. The event does not bubble, so it is caught on its way down. */
  doc.addEventListener('panel:setting-saved', function (event) {
    var form = event.target;
    if (!form.matches('[data-color-tag-form]')) return;
    var option = form.querySelector('input[type="radio"][value="' + root.CSS.escape(event.detail.values[0]) + '"]').closest('[data-tone]');
    var path = '/' + form.dataset.person + '/';
    // The card the edit window was opened from waits hidden behind it.
    var places = Array.from(doc.querySelectorAll('.ui-modal[data-window-card]')).filter(function (win) {
      return win.querySelector('[action*="' + path + '"], [data-modal-load*="' + path + '"]');
    });
    doc.querySelectorAll('[data-modal-load]').forEach(function (opener) {
      if (opener.getAttribute('data-modal-load').indexOf(path) !== -1 && opener.closest('tr')) places.push(opener.closest('tr'));
    });
    places.forEach(function (place) {
      place.querySelectorAll('.person-tag[data-tag="risk"]').forEach(function (tag) {
        var word = option.textContent.trim();
        tag.className = 'person-tag person-tag--' + option.dataset.tone;
        tag.textContent = word;
        if (tag.title) tag.title = 'ریسک: ' + word;
      });
    });
  }, true);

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
