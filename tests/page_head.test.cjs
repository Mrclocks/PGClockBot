"use strict";
const assert = require("node:assert/strict");
const {nextHome, isDanger, hasMenu} = require("../app/web/static/page-head.js");

// The page's other actions live in the «⋯» window on a phone and beside the title on a desktop.
assert.equal(nextHome(true, false), "window");
assert.equal(nextHome(false, true), "header");
// Already where they belong: nothing moves.
assert.equal(nextHome(true, true), null);
assert.equal(nextHome(false, false), null);

// A dangerous action is a red button under the rows, whether it is a button or the button of a form.
const element = (classes, children = []) => ({classList: {contains: (name) => classes.includes(name)}, children});
assert.equal(isDanger(element(["btn", "btn-danger"])), true);
assert.equal(isDanger(element([], [element([]), element(["btn", "btn-danger"])])), true);
assert.equal(isDanger(element(["btn", "btn-ghost"], [element([])])), false);
// One action is a circle of the header itself; «⋯» starts at two.
assert.deepEqual([0, 1, 2, 5].map(hasMenu), [false, false, true, true]);
console.log("Page header «⋯»: the actions move between the header and the window passed");
