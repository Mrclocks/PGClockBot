/* The shop's bank cards on the payment settings, each drawn as a card (DESIGN_SYSTEM.md §6-7). A touch opens the card in a window with
   one «ذخیره»; the list is kept in the hidden field and saved the way every setting of the page is (settings-autosave.js). */
(function (root) {
  "use strict";

  var MAX_CARDS = 12;
  var MIN_DIGITS = 16;
  var MAX_DIGITS = 19;
  var UNKNOWN_BANK = "کارت بانکی";
  // The first six digits say which bank gave the card.
  var BANKS = {
    "ملی": ["603799"], "سپه": ["589210", "627381", "636949", "639599", "505801", "639370"], "صنعت و معدن": ["627961"],
    "کشاورزی": ["603770", "639217"], "مسکن": ["628023"], "پست بانک": ["627760"], "توسعهٔ تعاون": ["502908"],
    "اقتصاد نوین": ["627412"], "پارسیان": ["622106", "627884", "639194"], "پاسارگاد": ["502229", "639347"],
    "کارآفرین": ["627488", "502910"], "سامان": ["621986"], "سینا": ["639346"], "سرمایه": ["639607"], "آینده": ["636214"],
    "شهر": ["502806", "504706"], "دی": ["502938"], "صادرات": ["603769"], "ملت": ["610433", "991975"],
    "تجارت": ["627353", "585983"], "رفاه": ["589463"], "ایران زمین": ["505785"], "گردشگری": ["505416"],
    "خاورمیانه": ["585947", "505809"], "مهر ایران": ["606373"], "رسالت": ["504172"], "ملل": ["606256"], "نور": ["507677"],
  };

  /** Only the digits of what was typed, Persian and Arabic ones as Latin. */
  function digitsOf(text) {
    return String(text || "").replace(/[۰-۹]/g, function (d) { return String(d.charCodeAt(0) - 0x06F0); })
      .replace(/[٠-٩]/g, function (d) { return String(d.charCodeAt(0) - 0x0660); }).replace(/\D/g, "");
  }

  function bankOf(number) {
    var start = digitsOf(number).slice(0, 6);
    var name = Object.keys(BANKS).find(function (bank) { return BANKS[bank].indexOf(start) !== -1; });
    if (!name) return UNKNOWN_BANK;
    return name.indexOf("بانک") === -1 ? "بانک " + name : name;
  }

  function inFours(number) { return digitsOf(number).replace(/(\d{4})(?=\d)/g, "$1 "); }

  function parse(text) {
    try {
      var list = JSON.parse(text || "[]");
      if (!Array.isArray(list)) return [];
      // Lists saved by older releases may hold the number as «card_number» and no id.
      return list.filter(function (item) { return item && typeof item === "object"; })
        .map(function (item, index) { return Object.assign({}, item, { id: item.id || "card" + index, number: item.number || item.card_number || "" }); });
    } catch (_) {
      return [];
    }
  }

  /** What is wrong with the card in the window, or "" when it can be saved. */
  function problemOf(cards, card) {
    var before = cards.find(function (other) { return other.id === card.id; });
    // A number kept from an older release may have another length; its card can still be switched off or renamed.
    var isKept = before && digitsOf(before.number) === card.number;
    if (!isKept && card.number.length < MIN_DIGITS) return "شمارهٔ کارت باید ۱۶ رقم باشد.";
    if (!isKept && card.number.length > MAX_DIGITS) return "این شماره از شمارهٔ کارت بلندتر است.";
    var isTwin = cards.some(function (other) { return other.id !== card.id && digitsOf(other.number) === card.number; });
    return isTwin ? "این کارت قبلاً ثبت شده است." : "";
  }

  /** The list with ``card`` in its old place, or at the end when it is new. */
  function withCard(cards, card) {
    var isKnown = cards.some(function (other) { return other.id === card.id; });
    var next = isKnown ? cards.map(function (other) { return other.id === card.id ? card : other; }) : cards.concat([card]);
    return next.map(function (item, index) { return Object.assign({}, item, { sort: index }); });
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { digitsOf: digitsOf, bankOf: bankOf, inFours: inFours, parse: parse, problemOf: problemOf, withCard: withCard };
    return;
  }

  var doc = root.document;
  var box = doc.querySelector("[data-bank-cards]");
  if (!box) return;
  var field = box.querySelector("[data-pay-dest-json]");
  var list = box.querySelector("[data-bank-card-list]");
  var add = box.querySelector("[data-bank-card-add]");
  doc.body.appendChild(box.parentNode.querySelector("[data-bank-card-window]").content);
  var modal = doc.getElementById("modal-bank-card");
  var form = modal.querySelector("form");
  var error = modal.querySelector(".flash.err");
  var remove = modal.querySelector("[data-bank-card-remove]");
  var opened = null;

  function make(tag, className, text) {
    var el = doc.createElement(tag);
    if (className) el.className = className;
    if (text) el.textContent = text;
    return el;
  }

  function line(start, end) {
    var row = make("span");
    row.append(start, end);
    return row;
  }

  function draw() {
    var cards = parse(field.value);
    list.querySelectorAll(".bank-card").forEach(function (el) { el.remove(); });
    cards.forEach(function (card, index) {
      var isOff = card.enabled === false;
      var button = make("button", isOff ? "bank-card is-off" : "bank-card");
      button.type = "button";
      button.setAttribute("aria-haspopup", "dialog");
      button.append(
        line(make("bdi", "", bankOf(card.number)), make("span", "bank-card-pill", "ویرایش")),
        make("span", "bank-card-number", inFours(card.number)),
        line(make("bdi", "", card.holder || "بدون نام صاحب کارت"), make("span", "", isOff ? "خاموش" : "کارت " + root.PanelNumbers.faDigits(index + 1)))
      );
      button.addEventListener("click", function () { show(card, button); });
      add.before(button);
    });
    add.hidden = cards.length >= MAX_CARDS;
  }

  function show(card, from) {
    opened = card;
    var style = card.button_style === undefined || card.button_style === null ? "inherit" : String(card.button_style);
    form.elements.number.value = inFours(card.number);
    form.elements.holder.value = card.holder || "";
    form.elements.enabled.checked = card.enabled !== false;
    form.elements.style.value = style;
    form.elements.style.dispatchEvent(new CustomEvent("change", { bubbles: true, detail: { fromSave: true } }));
    remove.hidden = !card.id;
    error.hidden = true;
    root.openModal(modal, { from: from });
  }

  function typed() {
    var card = Object.assign({}, opened, {
      id: opened.id || root.crypto.getRandomValues(new Uint32Array(2)).reduce(function (id, part) { return id + part.toString(16); }, "").slice(0, 12),
      number: digitsOf(form.elements.number.value), holder: form.elements.holder.value.trim(), enabled: form.elements.enabled.checked,
    });
    if (form.elements.style.value === "inherit") delete card.button_style; else card.button_style = form.elements.style.value;
    return card;
  }

  function fail(message) {
    error.textContent = message;
    error.hidden = false;
  }

  function close() { modal.querySelector(".icon-btn").click(); }

  /** Saved at once where the page saves by itself; elsewhere the list waits for the form's own button. */
  function save(cards) {
    var text = JSON.stringify(cards), owner = field.form;
    if (!root.panelAutosave || !root.panelAutosave.canSave(owner)) {
      field.value = text;
      field.dispatchEvent(new Event("input", { bubbles: true }));
      draw();
      close();
      return;
    }
    var buttons = modal.querySelectorAll('[type="submit"], [data-bank-card-remove]');
    buttons.forEach(function (button) { button.disabled = true; });
    root.panelAutosave.save(owner, field.name, [text]).then(function (result) {
      buttons.forEach(function (button) { button.disabled = false; });
      if (result.answer !== "ok") { fail(result.message || root.panelAutosave.unknownText); return; }
      field.value = text;
      field.dispatchEvent(new Event("input", { bubbles: true }));
      draw();
      close();
    });
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    event.stopPropagation();
    var cards = parse(field.value), card = typed(), problem = problemOf(cards, card);
    if (problem) fail(problem); else save(withCard(cards, card));
  });
  form.elements.number.addEventListener("input", function (event) {
    var input = event.target;
    // The number is put in fours only while it is typed at its end, so the caret never jumps.
    if (input.selectionStart === input.value.length) input.value = inFours(input.value);
  });
  remove.addEventListener("click", function () {
    var card = opened;
    root.panelConfirm({ title: "حذف کارت", message: "کارت " + inFours(card.number) + " حذف شود؟ مشتری‌ها دیگر آن را نمی‌بینند.", confirmLabel: "حذف", danger: true })
      .then(function (answer) {
        if (answer && answer.ok) save(parse(field.value).filter(function (other) { return other.id !== card.id; }));
      });
  });
  add.addEventListener("click", function () { show({ number: "", holder: "" }, add); });
  // «برگردان» puts the former list back in the field.
  field.addEventListener("change", draw);
  draw();
})(typeof window !== "undefined" ? window : globalThis);
