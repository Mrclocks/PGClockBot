"use strict";
// When a sideways drag changes the tab, and when it is only scrolling.
const assert = require("node:assert/strict");
const { directionOf, targetOf, isPassed, startsAtEdge } = require("../app/web/static/tab-swipe.js");

assert.equal(directionOf(6, 3), "", "too little to say");
assert.equal(directionOf(20, 4), "side");
assert.equal(directionOf(-20, 9), "side");
assert.equal(directionOf(20, 11), "scroll", "a slanted drag is scrolling");
assert.equal(directionOf(2, 30), "scroll");

// Persian: the first tab is on the right, the next one is pulled in from the left.
assert.equal(targetOf(0, 3, 50, true), 1);
assert.equal(targetOf(1, 3, -50, true), 0);
assert.equal(targetOf(0, 3, -50, true), -1, "nothing before the first");
assert.equal(targetOf(2, 3, 50, true), -1, "nothing after the last, and no way round");
assert.equal(targetOf(0, 3, -50, false), 1);
assert.equal(targetOf(1, 3, 0, true), -1);

assert.equal(isPassed(129, 390), false);
assert.equal(isPassed(-130, 390), true);
assert.deepEqual([5, 27, 28, 195, 362, 363].map((x) => startsAtEdge(x, 390)), [true, true, false, false, false, true]);

console.log("tab-swipe ok");
