/* Modals whose body is loaded on open (ds_fragment_modal in _ds.html): after the fragment lands its controls are
   set up and its save button is pinned to the modal footer; before the next load the old footer goes away. */
(function (root) {
  'use strict';

  function modalOf(node) {
    return node && node.closest ? node.closest('[data-fragment-modal]') : null;
  }

  /* panel.js lifts the save bar out of the form; when the form is replaced the lifted bar has no form left. */
  function dropOrphanFooters(modal, doc) {
    modal.querySelectorAll('.ui-modal-panel > .ui-modal-sticky-save[data-save-form]').forEach(function (footer) {
      if (!doc.getElementById(footer.getAttribute('data-save-form'))) footer.remove();
    });
  }

  function onLoaded(event, win) {
    var modal = modalOf(event.target);
    if (!modal) return;
    var doc = win.document;
    dropOrphanFooters(modal, doc);
    doc.dispatchEvent(new win.CustomEvent('panel:dom-ready', { detail: { root: event.target } }));
    if (typeof win.pinModalStickySave === 'function') win.pinModalStickySave(modal);
  }

  function onOpen(event, win) {
    var detail = event.detail || {};
    var modal = win.document.getElementById(detail.id || '');
    if (!modal || !modal.hasAttribute('data-fragment-modal')) return;
    /* The loader empties the body in the same event; look again once it has run. */
    Promise.resolve().then(function () { dropOrphanFooters(modal, win.document); });
  }

  /* One submission per open form: a second tap while the panel answers must not send the change twice. */
  function onSubmit(event) {
    if (event.defaultPrevented) return;
    var form = event.target;
    var modal = modalOf(form);
    if (!modal) return;
    if (form.dataset.sent === '1') { event.preventDefault(); return; }
    form.dataset.sent = '1';
  }

  var api = { dropOrphanFooters: dropOrphanFooters, onLoaded: onLoaded, onOpen: onOpen, onSubmit: onSubmit };
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  } else {
    root.document.addEventListener('panel:fragment-loaded', function (event) { onLoaded(event, root); });
    root.document.addEventListener('panel:modal-load', function (event) { onOpen(event, root); });
    root.document.addEventListener('submit', onSubmit);
  }
})(typeof window !== 'undefined' ? window : globalThis);
