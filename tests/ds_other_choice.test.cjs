"use strict";
// «دلخواه» in a row of chips: its box opens empty and waits for the end of the typing before it closes.
const assert = require("node:assert/strict");
const ds = require("../app/web/static/panel-ds.js");

const target = { value: "30" };
const box = { hidden: false, contains: (el) => el === target };
const group = {
  getAttribute: (name) => (name === "data-ds-other-field" ? "#box" : null),
  querySelector: () => box,
};
global.document = { querySelector: () => box };

// On the way to 300 the value is 30, a chip of its own: the box stays.
assert.equal(ds.isTypingOther(group, target, "input"), true);
// The typing is over: the chip may take the value and the box may close.
assert.equal(ds.isTypingOther(group, target, "change"), false);
// Another field, or a closed box, never holds the chips back.
assert.equal(ds.isTypingOther(group, {}, "input"), false);
box.hidden = true;
assert.equal(ds.isTypingOther(group, target, "input"), false);
assert.equal(ds.isTypingOther({ getAttribute: () => null, querySelector: () => null }, target, "input"), false);
console.log("ds_other_choice.test.cjs ok");
