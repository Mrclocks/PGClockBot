"use strict";
const assert = require("node:assert/strict");
const {nextHome} = require("../app/web/static/page-head.js");

// The page's other actions live in the «⋯» window on a phone and beside the title on a desktop.
assert.equal(nextHome(true, false), "window");
assert.equal(nextHome(false, true), "header");
// Already where they belong: nothing moves.
assert.equal(nextHome(true, true), null);
assert.equal(nextHome(false, false), null);
console.log("Page header «⋯»: the actions move between the header and the window passed");
