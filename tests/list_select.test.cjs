"use strict";
const assert = require("node:assert/strict");
const {countText, hasMoved} = require("../app/web/static/list-select.js");

assert.equal(countText(3, "کاربر"), "۳ کاربر انتخاب شد");
assert.equal(countText(0, "کاربر"), "انتخاب کنید");
// A finger that drifts a little is still holding; one that scrolls is not.
assert.equal(hasMoved({x: 10, y: 10}, {x: 14, y: 16}), false);
assert.equal(hasMoved({x: 10, y: 10}, {x: 10, y: 24}), true);
console.log("Tap list selection: count text and long-press movement passed");
