/* The two lists of an ordered choice (_order_board.html): move up and down, take out and put back, or drag. The order is
   written in one hidden field; a change of it is saved at once like a switch (settings-autosave.js). */
(function (root) {
  "use strict";

  /** The order after one press, and what is left out; null when the press changes nothing. */
  function pressed(order, key, act, isRequired) {
    var at = order.indexOf(key), next = order.slice();
    if (act === "add") return at === -1 ? next.concat(key) : null;
    if (at === -1) return null;
    if (act === "remove") return isRequired ? null : next.filter(function (other) { return other !== key; });
    var to = act === "up" ? at - 1 : at + 1;
    if (to < 0 || to >= next.length) return null;
    next.splice(at, 1);
    next.splice(to, 0, key);
    return next;
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { pressed: pressed };
    return;
  }

  var ACTS = { "btn-up": "up", "btn-down": "down", "btn-remove": "remove", "btn-add": "add" };

  function attach(board) {
    var field = board.querySelector("[data-order-value]");
    var active = board.querySelector('[data-zone="active"]');
    var pool = board.querySelector('[data-zone="pool"]');
    var empty = pool.querySelector(".pool-empty");
    var dragged = null;
    var toDefault = board.querySelector("[data-put-default]");
    // An item this shop is not offered is not on the board.
    var shipped = board.dataset.shipped.split(",").filter(function (key) { return board.querySelector('.dnd-item[data-key="' + key + '"]'); });

    function itemsOf(list) { return Array.prototype.slice.call(list.querySelectorAll(".dnd-item")); }
    function orderNow() { return itemsOf(active).map(function (item) { return item.dataset.key; }); }

    function dress(item, zone) {
      var kind = zone === "pool" ? "pool" : item.dataset.required ? "required" : "active";
      item.querySelector(".dnd-actions").replaceWith(
        board.querySelector('[data-order-controls="' + kind + '"]').content.firstElementChild.cloneNode(true));
      item.draggable = zone === "active";
    }

    /** «پیش‌فرض» stands while the order is not the shipped one. */
    function offerDefault() { toDefault.hidden = orderNow().join(",") === shipped.join(","); }

    /** Draws ``order``; an item already in its list keeps its buttons, so the focus stays on the one pressed. */
    function draw(order) {
      var all = {};
      itemsOf(board).forEach(function (item) { all[item.dataset.key] = item; });
      itemsOf(active).forEach(function (item) {
        if (order.indexOf(item.dataset.key) !== -1) return;
        dress(item, "pool");
        pool.insertBefore(item, empty);
      });
      order.forEach(function (key, index) {
        var item = all[key], place = itemsOf(active)[index] || null;
        if (!item) return;
        if (item.parentNode !== active) dress(item, "active");
        if (place !== item) active.insertBefore(item, place);
      });
      empty.hidden = itemsOf(pool).length > 0;
      offerDefault();
    }

    function commit() {
      offerDefault();
      var value = orderNow().join(",");
      if (value === field.value) return;
      field.value = value;
      field.dispatchEvent(new Event("change", { bubbles: true }));
    }

    board.addEventListener("click", function (event) {
      var button = event.target.closest(".dnd-actions button"), item = button && button.closest(".dnd-item");
      if (!item) return;
      var name = Object.keys(ACTS).find(function (key) { return button.classList.contains(key); });
      var next = pressed(orderNow(), item.dataset.key, ACTS[name], Boolean(item.dataset.required));
      if (!next) return;
      draw(next);
      // Moving a node drops its focus.
      (item.contains(button) ? button : item.querySelector("button")).focus({ preventScroll: true });
      commit();
    });

    toDefault.addEventListener("click", function () { draw(shipped); commit(); });
    itemsOf(active).forEach(function (item) { item.draggable = true; });
    active.addEventListener("dragstart", function (event) {
      dragged = event.target.closest(".dnd-item");
      if (!dragged) return;
      dragged.classList.add("is-dragging");
      event.dataTransfer.setData("text/plain", dragged.dataset.key);
      event.dataTransfer.effectAllowed = "move";
    });
    active.addEventListener("dragover", function (event) {
      if (!dragged) return;
      event.preventDefault();
      var over = event.target.closest(".dnd-item");
      if (!over || over === dragged) return;
      var box = over.getBoundingClientRect();
      active.insertBefore(dragged, event.clientY - box.top < box.height / 2 ? over : over.nextSibling);
    });
    active.addEventListener("dragend", function () {
      if (!dragged) return;
      dragged.classList.remove("is-dragging");
      dragged = null;
      commit();
    });

    // «برگردان», or a refusal: the field already holds the former order.
    field.addEventListener("change", function (event) {
      if (event.detail && event.detail.fromSave) draw(field.value.split(",").filter(Boolean));
    });
    // Before anything is touched the field says what is drawn, so an order the page corrected is not taken for a change.
    field.value = orderNow().join(",");
    offerDefault();
  }

  root.document.querySelectorAll("[data-order-board]").forEach(attach);
})(typeof window !== "undefined" ? window : globalThis);
