/* Choosing several rows of a tap list (table.li-tap, DESIGN_SYSTEM.md §5). A tap opens a row; «انتخاب» or a long press
   turns the rows into choices, with «انتخاب همه» above them and what can be done to them at the bottom.
   panel.js owns the boxes, the eligible actions and sending them; this file only switches the list between its two
   ways of being touched. */
(function () {
  "use strict";

  var HOLD_MS = 500;
  // A finger that moved this far is scrolling, not holding.
  var MOVE_PX = 10;

  /** What stands in the place of the list's count while choosing. */
  function countText(chosen, noun) {
    if (!chosen) return "انتخاب کنید";
    return Number(chosen).toLocaleString("fa-IR") + " " + noun + " انتخاب شد";
  }

  function hasMoved(start, now) {
    return Math.abs(now.x - start.x) > MOVE_PX || Math.abs(now.y - start.y) > MOVE_PX;
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { countText: countText, hasMoved: hasMoved };
    return;
  }

  function bind(table) {
    var toggle = table.querySelector("[data-select-toggle]");
    if (!toggle) return;
    var label = toggle.querySelector("[data-select-label]");
    var count = table.querySelector("[data-select-count]");
    var plainCount = count ? count.textContent : "";
    var startWord = label.textContent;
    var isChoosing = false;

    function boxes() {
      return Array.prototype.slice.call(table.querySelectorAll(".table-select-input"));
    }

    function showCount() {
      if (!count) return;
      var chosen = boxes().filter(function (box) { return box.checked; }).length;
      count.textContent = isChoosing ? countText(chosen, count.getAttribute("data-select-count") || (window.panelRowCard && window.panelRowCard.nounOf(plainCount)) || "مورد") : plainCount;
    }

    function setChoosing(on) {
      if (on === isChoosing) return;
      isChoosing = on;
      table.classList.toggle("is-selecting", on);
      toggle.setAttribute("aria-pressed", String(on));
      label.textContent = on ? "لغو" : startWord;
      if (!on) boxes().forEach(function (box) { box.checked = false; });
      // panel.js redraws the actions from the boxes on this event.
      var first = boxes()[0];
      if (first) first.dispatchEvent(new Event("change", { bubbles: true }));
      showCount();
    }

    function choose(row) {
      var box = row.querySelector(".table-select-input");
      if (!box) return;
      setChoosing(true);
      box.checked = true;
      box.dispatchEvent(new Event("change", { bubbles: true }));
    }

    toggle.addEventListener("click", function () { setChoosing(!isChoosing); });
    table.addEventListener("change", showCount);
    // panel.js ticks the rows on the click of «انتخاب همه», after its change event.
    table.addEventListener("click", function (e) {
      if (e.target.closest(".table-select-all-input")) setTimeout(showCount, 0);
    });
    document.addEventListener("keydown", function (e) {
      if (isChoosing && e.key === "Escape" && !document.querySelector(".ui-modal.open")) {
        setChoosing(false);
        toggle.focus();
      }
    });

    /* The long press is a shortcut; the button does the same for a mouse, a keyboard and a screen reader. */
    var timer = 0;
    var start = null;
    var swallowClick = false;
    function drop() { clearTimeout(timer); start = null; }
    table.addEventListener("pointerdown", function (e) {
      swallowClick = false;
      var row = e.pointerType === "touch" && !isChoosing && e.target.closest("tbody tr");
      if (!row) return;
      start = { x: e.clientX, y: e.clientY };
      timer = setTimeout(function () {
        start = null;
        swallowClick = true;
        choose(row);
      }, HOLD_MS);
    });
    table.addEventListener("pointermove", function (e) {
      if (start && hasMoved(start, { x: e.clientX, y: e.clientY })) drop();
    });
    ["pointerup", "pointercancel"].forEach(function (name) { table.addEventListener(name, drop); });
    table.addEventListener("contextmenu", function (e) { if (swallowClick || start) e.preventDefault(); });
    // The tap that ends a long press must not open the row or untick what it just chose.
    table.addEventListener("click", function (e) {
      if (!swallowClick) return;
      swallowClick = false;
      e.preventDefault();
      e.stopPropagation();
    }, true);
  }

  document.querySelectorAll("table.li-tap").forEach(bind);
})();
