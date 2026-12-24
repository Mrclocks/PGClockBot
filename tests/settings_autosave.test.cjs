"use strict";
const assert = require("node:assert/strict");
const { withField, valuesOf, isTyped, answerOf } = require("../app/web/static/settings-autosave.js");

// One switch is sent with everything else as it was last saved, never with text that is still being typed.
const saved = [["s_name", "old"], ["s_on", "1"], ["s_ids", "1"], ["s_ids", "2"], ["s_photo", { name: "", size: 0 }]];
assert.deepEqual(withField(saved, "s_on", []), [["s_name", "old"], ["s_ids", "1"], ["s_ids", "2"]]);
assert.deepEqual(withField(saved, "s_ids", ["2"]), [["s_name", "old"], ["s_on", "1"], ["s_ids", "2"]]);
assert.deepEqual(valuesOf(saved, "s_ids"), ["1", "2"]);
assert.deepEqual(valuesOf(saved, "s_missing"), []);

// The button waits for typed text only: a switch and the CSRF field do not bring it back.
const typed = saved.map(([key, value]) => [key, key === "s_name" ? "new" : value]);
assert.equal(isTyped(saved, typed, ["s_on"]), true);
assert.equal(isTyped(saved, saved.filter(([key]) => key !== "s_on"), ["s_on"]), false);
assert.equal(isTyped(saved, saved.concat([["csrf_token", "x"]]), []), false);

// An answer that says neither is not called a success.
assert.equal(answerOf("http://p/settings?tab=a&saved=1", ""), "ok");
assert.equal(answerOf("http://p/users?ok=x", ""), "ok");
assert.equal(answerOf("http://p/settings?err=x&saved=1", ""), "err");
assert.equal(answerOf("http://p/settings?saved=1", "نام خالی است"), "err");
assert.equal(answerOf("http://p/settings", ""), null);
console.log("settings-autosave ok");
