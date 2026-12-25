"use strict";
const assert = require("node:assert/strict");
const {fold, matches} = require("../app/web/static/list-find.js");

// Digits, Arabic letters and the half-space never stand between a typed word and a name.
assert.equal(fold(" پلن ۱۰ گیگ "), "پلن 10 گیگ");
assert.equal(fold("طلايي"), fold("طلایی"));
assert.equal(fold("يك‌ماهه"), "یک ماهه");

const row = {text: "طلایی ۳۰ روزه", state: "on"};
assert.equal(matches(row, "", ""), true);
assert.equal(matches(row, "30", ""), true);
assert.equal(matches(row, "30", "off"), false);
assert.equal(matches(row, "نقره", "on"), false);
assert.equal(matches({text: "x", state: ""}, "", "on"), false);
console.log("List search: names, digits and the on/off filter passed");
