/* «پیش‌فرض» inside the field of a short text: it stands only while the saved text is not the shipped one, so the field
   does not change under the finger while a text is typed. A tap puts the shipped text back and saves it at once,
   with «برگردان» (DESIGN_SYSTEM.md §6-2). A long text has it in its own window
   (settings-text-rows.js), an order beside its title (order-board.js), and a colour as a word in its list (panel.js). */
(function (root) {
  "use strict";

  function sameText(one, other) { return String(one).replace(/\r\n/g, "\n") === String(other).replace(/\r\n/g, "\n"); }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { sameText: sameText };
    return;
  }

  var doc = root.document;
  if (!root.panelAutosave) return;

  function attach(form) {
    var pairs = [];
    function offer(pair, saved) { pair.button.hidden = sameText(saved, pair.field.dataset.shipped); }
    form.querySelectorAll(".text-default > [data-put-default]").forEach(function (button) {
      var pair = { button: button, field: button.parentNode.querySelector("[data-shipped]") };
      pairs.push(pair);
      // Not ``value``: a browser may bring back what was typed before a reload.
      offer(pair, pair.field.defaultValue);
    });
    pairs.forEach(function (pair) {
      pair.button.addEventListener("click", function (event) {
        var field = pair.field;
        root.panelAutosave.put(form, field.name, field.dataset.shipped);
        // The button leaves with the press; from the keyboard the focus goes on in the field.
        if (event.detail === 0) field.focus({ preventScroll: true });
      });
    });
    form.addEventListener("panel:setting-saved", function (event) {
      pairs.forEach(function (pair) { if (pair.field.name === event.detail.name) offer(pair, event.detail.values[0]); });
      // The closed row of a menu says its title (_settings_screens.html).
      var fold = form.querySelector('[data-fold-says="' + event.detail.name + '"]');
      if (!fold) return;
      var text = event.detail.values[0], field = fold.querySelector('[name="' + event.detail.name + '"]');
      fold.querySelector("summary small").textContent = text && !sameText(text, field.dataset.shipped) ? text : "پیش‌فرض";
    });
  }

  doc.querySelectorAll("form[data-autosave]").forEach(function (form) { if (root.panelAutosave.canSave(form)) attach(form); });
})(typeof window !== "undefined" ? window : globalThis);
