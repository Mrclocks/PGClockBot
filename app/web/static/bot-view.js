/* The bot as the customer sees it, on the settings that change it (DESIGN_SYSTEM.md §6-8): the first message and the main menu.
   Both follow the page's own fields while they are being changed, before anything is saved. */
(function (root) {
  "use strict";

  /** ``text`` with its {variables} filled; one that is not known stays as it was typed. */
  function fill(text, vars) {
    return String(text || "").replace(/\{(\w+)\}/g, function (whole, name) {
      return Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : whole;
    });
  }

  function inRowsOf(keys, width) {
    var rows = [];
    for (var i = 0; i < keys.length; i += width) rows.push(keys.slice(i, i + width));
    return rows;
  }

  /** The keys in rows, by the rule of menu_rows.arrange: the rows saved in the bot hold while the order still fits them,
      a key they do not know stays in its default row, and otherwise the menu is in rows of ``width``. */
  function rowsOf(keys, width, saved) {
    var defaults = inRowsOf(keys, width);
    if (!saved) return defaults;
    var place = {}, defaultRow = {}, at = 0;
    saved.forEach(function (row, index) { row.forEach(function (key) { place[key] = { row: index, at: at++ }; }); });
    defaults.forEach(function (row, index) { row.forEach(function (key) { defaultRow[key] = index; }); });
    var known = keys.filter(function (key) { return place[key]; });
    if (known.some(function (key, i) { return i && place[key].at < place[known[i - 1]].at; })) return defaults;
    var rows = [], last = "";
    keys.forEach(function (key) {
      var group = place[key] ? "saved" + place[key].row : "default" + defaultRow[key];
      if (group === last) rows[rows.length - 1].push(key); else rows.push([key]);
      last = group;
    });
    return rows;
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { fill: fill, rowsOf: rowsOf };
    return;
  }

  var doc = root.document;
  var box = doc.querySelector("[data-bot-view]");
  if (!box) return;
  var view = JSON.parse(box.getAttribute("data-bot-view"));
  var words = box.querySelector("[data-bot-view-text]");
  var menu = box.querySelector("[data-bot-view-menu]");
  var buttons = {};
  view.menu.buttons.forEach(function (button) { buttons[button.key] = button; });

  function fieldOf(name) { return doc.querySelector('[name="' + name + '"], [name="s_' + name + '"]'); }
  function valueOf(name, saved) {
    var field = fieldOf(name);
    return field ? field.value : saved;
  }

  function isOn(name, saved) {
    var box = doc.querySelector('input[type="checkbox"][name="' + name + '"]');
    return box ? box.checked : saved;
  }

  function drawText() {
    var vars = Object.assign({}, view.vars, { shop_title: valueOf("shop_title", view.vars.shop_title) });
    var text = fill(root.MessageButtons.plainText(valueOf("welcome_text", view.welcome)), vars).trim();
    words.textContent = text || "پیام خوش‌آمد خالی است.";
    words.classList.toggle("is-empty", !text);
  }

  function keyEl(button) {
    var el = doc.createElement("span");
    el.className = "tg-key";
    el.textContent = button.text;
    if (button.tone) el.dataset.tone = button.tone;
    return el;
  }

  function drawMenu() {
    var order = valueOf("menu_order", view.menu.order).split(",").filter(function (key) { return buttons[key]; });
    var rows = rowsOf(order, valueOf("menu_layout", view.menu.layout) === "classic" ? 1 : 2, view.menu.rows)
      .map(function (row) { return row.map(function (key) { return buttons[key]; }); });
    if (view.menu.footer && isOn("show_restart_button", view.menu.has_footer)) rows.push([{ text: view.menu.footer }]);
    menu.replaceChildren.apply(menu, rows.map(function (row) {
      var line = doc.createElement("div");
      line.className = "tg-key-row";
      line.append.apply(line, row.map(keyEl));
      return line;
    }));
  }

  doc.addEventListener("input", drawText);
  // The order board writes its order into a hidden field, and «برگردان» puts the former one back.
  doc.addEventListener("change", function () { drawText(); drawMenu(); });
  drawText();
  drawMenu();
})(typeof window !== "undefined" ? window : globalThis);
