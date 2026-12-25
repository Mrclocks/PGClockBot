"use strict";
const assert = require("node:assert/strict");
const { withField, valuesOf, typedNames, answerOf } = require("../app/web/static/settings-autosave.js");

// One switch is sent with everything else as it was last saved, never with text that is still being typed.
const saved = [["s_name", "old"], ["s_on", "1"], ["s_ids", "1"], ["s_ids", "2"]];
const photo = ["s_photo", { name: "", size: 0 }];
assert.deepEqual(withField(saved, "s_on", []), [["s_name", "old"], ["s_ids", "1"], ["s_ids", "2"]]);
assert.deepEqual(withField(saved, "s_ids", ["2"]), [["s_name", "old"], ["s_on", "1"], ["s_ids", "2"]]);
assert.deepEqual(valuesOf(saved, "s_ids"), ["1", "2"]);
assert.deepEqual(valuesOf(saved, "s_missing"), []);

// The button waits for typed text only: a switch and the CSRF field do not bring it back.
const typed = saved.map(([key, value]) => [key, key === "s_name" ? "new" : value]);
assert.deepEqual(typedNames(saved, typed, ["s_on"]), ["s_name"]);
assert.deepEqual(typedNames(saved, saved.filter(([key]) => key !== "s_on"), ["s_on"]), []);
assert.deepEqual(typedNames(saved, saved.concat([["csrf_token", "x"]]), []), []);
assert.deepEqual(typedNames(saved, saved, []), []);
// A field for a file waits for the button only while a file is chosen, also after another field was saved.
const withPhoto = withField(saved.concat([photo]), "s_on", []);
assert.deepEqual(typedNames(withPhoto, withPhoto, []), []);
assert.deepEqual(typedNames(withPhoto, withPhoto.map(([key, value]) => [key, key === "s_photo" ? { name: "a.png", size: 9 } : value]), []), ["s_photo"]);

// An answer that says neither is not called a success.
assert.equal(answerOf("http://p/settings?tab=a&saved=1", ""), "ok");
assert.equal(answerOf("http://p/users?ok=x", ""), "ok");
assert.equal(answerOf("http://p/settings?err=x&saved=1", ""), "err");
assert.equal(answerOf("http://p/settings?saved=1", "نام خالی است"), "err");
assert.equal(answerOf("http://p/connection-status?error=x", ""), "err");
assert.equal(answerOf("http://p/settings", ""), null);
console.log("settings-autosave ok");
