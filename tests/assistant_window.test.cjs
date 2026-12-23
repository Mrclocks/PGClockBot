"use strict";
// The assistant's small decisions: which page is a customer's, when a message may go, and the keyboard's height.
const assert = require("node:assert/strict");
const { customerFrom } = require("../app/web/static/assistant-button.js");
const { keyboardInset, sendable } = require("../app/web/static/assistant.js");

assert.equal(customerFrom("/users/42/edit"), 42);
assert.equal(customerFrom("/users/42"), 42);
for (const path of ["/users", "/users/42x/edit", "/resellers/42/edit", "/x/users/42/edit", "/users/99999999999/edit", null]) {
  assert.equal(customerFrom(path), 0, String(path));
}

assert.equal(sendable("  سلام ", false), "سلام");
assert.equal(sendable("سلام", true), "");
assert.equal(sendable("   ", false), "");
assert.equal(sendable(null, false), "");

assert.equal(keyboardInset(800, 500, 0), 300);
assert.equal(keyboardInset(800, 500, 300), 0);
assert.equal(keyboardInset(500, 500.4, 0), 0);
