/* A long text of a settings page is one row: its name and how it starts now. The row opens the text in a window with one
   «ذخیره» (DESIGN_SYSTEM.md §6-2). The field itself moves into the window and back, so what is bound to it (the list of
   its variables) goes with it. Without this script the fields stand on the page and the form's own button saves them. */
(function (root) {
  "use strict";

  var DEFAULT_TEXT = "متن پیش‌فرض";
  var PREVIEW_LENGTH = 80;
  var MODAL_ID = "modal-settings-text";

  /** A Persian line that starts with an emoji or a Latin word («QR …») still reads from the right. */
  function directionOf(text) { return /[\u0600-\u06FF]/.test(text) ? "rtl" : "auto"; }

  /** One line of what the text says, without its tags; an empty text means the default one is sent, or what
      ``whenEmpty`` says for a text that has no default. */
  function previewOf(text, whenEmpty) {
    var line = String(text || "").replace(/<[^>]*>/g, "").replace(/\s+/g, " ").trim();
    if (!line) return whenEmpty || DEFAULT_TEXT;
    return line.length > PREVIEW_LENGTH ? line.slice(0, PREVIEW_LENGTH - 1).trim() + "…" : line;
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { previewOf: previewOf, directionOf: directionOf, DEFAULT_TEXT: DEFAULT_TEXT };
    return;
  }

  var doc = root.document;
  var open = null;

  function make(tag, className, text) {
    var node = doc.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function icon(path) {
    var holder = doc.createElement("template");
    holder.innerHTML = '<svg class="btn-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' + path + '"/></svg>';
    return holder.content.firstChild;
  }

  function modal() {
    var found = doc.getElementById(MODAL_ID);
    if (found) return found;
    var box = make("div", "ui-modal ds");
    box.id = MODAL_ID;
    box.hidden = true;
    box.innerHTML = '<div class="ui-modal-backdrop" data-modal-close></div>' +
      '<div class="ui-modal-panel" role="dialog" aria-modal="true" aria-labelledby="' + MODAL_ID + '-title">' +
      '<div class="ui-modal-head ds-head"><div class="ds-head-row"><div class="modal-title"><div class="modal-title-copy"><h2 id="' + MODAL_ID + '-title"></h2></div></div>' +
      '<button type="button" class="icon-btn" data-modal-close aria-label="بستن"></button></div></div>' +
      '<form method="post" class="form-stack ds-body" novalidate><div class="flash err" id="settings-text-form-err" role="alert" hidden></div>' +
      '<div data-text-place></div><div class="ui-modal-sticky-save ds-foot"><div class="ds-foot-btns">' +
      '<button type="submit" class="btn"><span>ذخیره</span></button><button type="button" class="btn btn-ghost" data-text-default><span>پیش‌فرض</span></button></div></div></form></div>';
    box.querySelector(".icon-btn").appendChild(icon("M6 6l12 12M18 6L6 18"));
    var send = box.querySelector('[type="submit"]');
    send.insertBefore(icon("M5 4h11l3 3v13H5zM8 4v5h7V4M8 20v-6h8v6"), send.firstChild);
    var toDefault = box.querySelector("[data-text-default]");
    toDefault.insertBefore(icon("M20 11a8 8 0 0 0-14.5-4.5L4 8M4 4v4h4M4 13a8 8 0 0 0 14.5 4.5L20 16M20 20v-4h-4"), toDefault.firstChild);
    doc.body.appendChild(box);
    toDefault.addEventListener("click", function () {
      open.field.value = open.field.dataset.shipped;
      open.field.dispatchEvent(new Event("input", { bubbles: true }));
    });
    box.querySelector("form").addEventListener("submit", submit);
    // However the window is closed, the field goes home; a text that was not saved is what it was.
    new MutationObserver(function () { if (box.hidden && open) giveBack(); }).observe(box, { attributes: true, attributeFilter: ["hidden"] });
    return box;
  }

  /** «پیش‌فرض» puts the shipped text in the field, to be read and saved; nothing to do while it is already there. */
  function offerDefault() {
    if (open) modal().querySelector("[data-text-default]").disabled = open.field.value === open.field.dataset.shipped;
  }

  function closeOf(box) { return box.querySelector(".icon-btn"); }

  function giveBack() {
    var was = open;
    open = null;
    was.field.value = was.saved;
    was.field.dispatchEvent(new Event("input", { bubbles: true }));
    was.label.hidden = true;
    was.home.appendChild(was.label);
    refresh(was.row, was.field);
  }

  function refresh(row, field) {
    var line = row.querySelector("small");
    line.textContent = previewOf(field.value, field.dataset.emptyText);
    line.dir = directionOf(line.textContent);
  }

  function submit(event) {
    event.preventDefault();
    event.stopPropagation();
    var box = modal(), was = open, button = box.querySelector('[type="submit"]'), text = was.field.value;
    var error = box.querySelector(".flash.err");
    if (text === was.saved) { closeOf(box).click(); return; }
    button.disabled = true;
    error.hidden = true;
    root.panelAutosave.save(was.form, was.field.name, [text]).then(function (result) {
      button.disabled = false;
      if (open !== was) return;
      if (result.answer === "ok") {
        was.saved = text;
        closeOf(box).click();
        return;
      }
      error.textContent = result.message || root.panelAutosave.unknownText;
      error.hidden = false;
    });
  }

  function show(form, item, label, field, row, title) {
    var box = modal();
    open = { form: form, home: item, label: label, field: field, row: row, saved: field.value };
    box.querySelector("h2").textContent = title;
    box.querySelector(".flash.err").hidden = true;
    // Decided when the window opens, so the foot does not change under the finger while a text is typed.
    box.querySelector("[data-text-default]").hidden = !("shipped" in field.dataset) || field.value === field.dataset.shipped;
    offerDefault();
    label.hidden = false;
    box.querySelector("[data-text-place]").appendChild(label);
    root.openModal(box, { from: row });
  }

  /** The name of the field. It becomes the title of the window, so in the label only a screen reader still needs it. */
  function takeName(label) {
    var words = Array.prototype.filter.call(label.childNodes, function (node) { return node.nodeType === 3 && node.textContent.trim(); });
    var name = words.map(function (node) { return node.textContent.trim(); }).join(" ");
    words.forEach(function (node) { node.remove(); });
    if (name) label.insertBefore(make("span", "sr-only", name), label.firstChild);
    return name;
  }

  function attach(form) {
    form.querySelectorAll(".setting-item > label > textarea[name]").forEach(function (field) {
      var label = field.parentNode, item = label.parentNode, title = takeName(label);
      if (!title) return;
      var row = make("button", "setting-text-row");
      row.type = "button";
      row.setAttribute("aria-haspopup", "dialog");
      var copy = make("span", "setting-copy");
      copy.appendChild(make("strong", "", title));
      copy.appendChild(make("small", "muted"));
      row.appendChild(copy);
      row.appendChild(icon("M15 6l-6 6 6 6"));
      row.lastChild.setAttribute("class", "hub-chev");
      label.hidden = true;
      item.insertBefore(row, label);
      refresh(row, field);
      row.addEventListener("click", function () { show(form, item, label, field, row, title); });
      // «برگردان» puts the former text back in the field.
      field.addEventListener("change", function () { if (!open) refresh(row, field); });
      field.addEventListener("input", offerDefault);
    });
  }

  if (!root.panelAutosave) return;
  doc.querySelectorAll("form[data-autosave]").forEach(attach);
})(typeof window !== "undefined" ? window : globalThis);
