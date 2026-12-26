/* Asks before a modal with unsaved edits closes. The state of the modal's POST forms is taken when the person first
   touches them (not when the modal opens: its fields may be filled by a script after that) and compared when the
   modal is asked to close. A form that stores every change at once (data-saves-itself) has nothing to lose. */
(function (root) {
  "use strict";

  var CLOSERS = "[data-modal-close], [data-modal-close-strip], [data-modal-close-nav]";
  var CONFIRM_ID = "modal-confirm";

  /** Everything the forms would send, as one comparable text. */
  function stateOf(entryLists) {
    return JSON.stringify(entryLists.map(function (entries) {
      return entries
        .filter(function (entry) { return entry[0] !== "csrf_token"; })
        .map(function (entry) {
          var value = entry[1];
          return [entry[0], typeof value === "string" ? value : value.name + ":" + value.size];
        });
    }));
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { stateOf: stateOf };
    return;
  }

  var doc = root.document;
  var touched = new WeakMap();

  function readState(modal) {
    var forms = Array.prototype.filter.call(modal.querySelectorAll("form"), function (form) {
      return form.method === "post" && !form.hasAttribute("data-saves-itself");
    });
    return stateOf(forms.map(function (form) { return Array.from(new FormData(form).entries()); }));
  }

  function editedModal(node) {
    var modal = node && node.closest ? node.closest(".ui-modal") : null;
    return modal && modal.id !== CONFIRM_ID ? modal : null;
  }

  function remember(event) {
    var modal = editedModal(event.target);
    if (modal && !touched.has(modal) && event.target.closest("form")) touched.set(modal, readState(modal));
  }

  function hasUnsavedEdits(modal) {
    return touched.has(modal) && touched.get(modal) !== readState(modal);
  }

  function askThen(modal, close) {
    root.panelConfirm({
      title: "بستن بدون ذخیره؟",
      message: "تغییرهایی که در این پنجره داده‌اید ذخیره نشده است و با بستن آن از بین می‌رود.",
      confirmLabel: "بستن بدون ذخیره",
      warn: true,
    }).then(function (answer) {
      if (!answer || !answer.ok) return;
      touched.delete(modal);
      close();
    });
  }

  ["pointerdown", "keydown", "focusin"].forEach(function (type) { doc.addEventListener(type, remember, true); });

  // Sent: what is on the screen is the saved state from here on.
  doc.addEventListener("submit", function (event) {
    var modal = editedModal(event.target);
    if (modal) touched.delete(modal);
  }, true);

  /* A card beside its list (side-card.js) leaves the page in use, so whatever would put something else in its place
     asks first too. */
  doc.addEventListener("click", function (event) {
    var beside = doc.querySelector(".ui-modal[data-beside].open");
    var next = beside && event.target.closest ? event.target.closest("[data-modal-open], [data-row-card], a[href]") : null;
    if (!next || next.target === "_blank" || next.closest(".ui-modal") || !root.panelConfirm || !hasUnsavedEdits(beside)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    askThen(beside, function () { next.click(); });
  }, true);

  doc.addEventListener("click", function (event) {
    var closer = event.target.closest ? event.target.closest(CLOSERS) : null;
    if (!closer || closer.classList.contains("ui-modal")) return;
    var modal = editedModal(closer);
    if (!modal) return;
    if (!root.panelConfirm || !hasUnsavedEdits(modal)) {
      touched.delete(modal);
      return;
    }
    event.preventDefault();
    event.stopImmediatePropagation();
    askThen(modal, function () { closer.click(); });
  }, true);

  doc.addEventListener("keydown", function (event) {
    // Already handled: the confirm dialog (panel.js) closes itself on Escape.
    if (event.key !== "Escape" || event.defaultPrevented || doc.querySelector(".ui-select.open")) return;
    var confirm = doc.getElementById(CONFIRM_ID);
    if (confirm && confirm.classList.contains("open")) return;
    var modal = doc.querySelector(".ui-modal.open.is-front") || doc.querySelector(".ui-modal.open");
    var closer = modal && modal.querySelector(CLOSERS);
    if (!closer || !root.panelConfirm || !hasUnsavedEdits(modal)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    askThen(modal, function () { closer.click(); });
  }, true);
})(typeof window !== "undefined" ? window : globalThis);
