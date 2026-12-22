"use strict";
const assert = require("node:assert/strict");
const { stateOf } = require("../app/web/static/modal-unsaved.js");

const before = stateOf([[["name", "نقره‌ای"], ["price", "100"]]]);
assert.equal(stateOf([[["name", "نقره‌ای"], ["price", "100"]]]), before);
assert.notEqual(stateOf([[["name", "طلایی"], ["price", "100"]]]), before);

// A switch that is off sends nothing, so turning it on is a change.
assert.notEqual(stateOf([[["name", "نقره‌ای"], ["price", "100"], ["is_active", "on"]]]), before);

// The security token is not an edit; a chosen file is.
assert.equal(stateOf([[["csrf_token", "a"]]]), stateOf([[["csrf_token", "b"]]]));
assert.notEqual(stateOf([[["photo", { name: "", size: 0 }]]]), stateOf([[["photo", { name: "a.png", size: 9 }]]]));
console.log("modal_unsaved tests passed");
