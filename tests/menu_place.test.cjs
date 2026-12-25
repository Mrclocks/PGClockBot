"use strict";
const assert = require("node:assert/strict");
const { menuBox, hasMoved } = require("../app/web/static/menu-place.js");

const view = { left: 0, top: 0, right: 390, bottom: 700 };
const button = (top, left = 40, width = 300) => ({ left, right: left + width, top, bottom: top + 46 });
const size = { width: 180, height: 240 };

// Room below: 8 under the button, on its right edge.
assert.deepEqual(menuBox(button(100), size, view), { left: 160, top: 154, width: 180, height: 240, up: false, scrolls: false });
// No room below: 8 above it.
const up = menuBox(button(600), size, view);
assert.equal(up.up, true);
assert.equal(up.top + up.height, 592);
// Room on neither side: the roomier one, and the menu scrolls inside.
const tall = menuBox(button(300), { width: 180, height: 900 }, view);
assert.equal(tall.up, false);
assert.equal(tall.scrolls, true);
assert.equal(tall.top + tall.height, 692);
// The longest list is capped even with room to spare.
assert.equal(menuBox(button(20), { width: 180, height: 500 }, view, { limit: 280 }).height, 280);
// A «⋯» button shares its left edge, and the right one when the menu would leave the screen.
assert.equal(menuBox(button(100, 16, 34), size, view, { align: "left" }).left, 16);
assert.equal(menuBox(button(100, 340, 34), size, view, { align: "left" }).left, 194);

// Wherever the button is and however small the screen (a keyboard is up), the menu stays on the visible part.
for (const bottom of [240, 420, 700]) {
  for (const shift of [0, 180]) {
    const seen = { left: 0, top: shift, right: 390, bottom: shift + bottom };
    for (let top = shift; top + 46 <= shift + bottom; top += 7) {
      for (const width of [60, 180, 900]) {
        const box = menuBox(button(top), { width, height: 400 }, seen);
        assert.ok(box.left >= 8 && box.left + box.width <= 382, "sideways");
        assert.ok(box.top >= seen.top + 8 && box.top + box.height <= seen.bottom - 8, "up and down");
      }
    }
  }
}
assert.equal(hasMoved({ top: 100, left: 0 }, { top: 103, left: 0 }), false);
assert.equal(hasMoved({ top: 100, left: 0 }, { top: 120, left: 0 }), true);
console.log("Menu place: opens to the free side and never leaves the screen");
