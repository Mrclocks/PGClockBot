"use strict";
const assert = require("node:assert");
const test = require("node:test");
const { canStart, outcome, stepMark } = require("../app/web/static/setup-migration.js");

test("the page reloads only when the phase moved on", () => {
  assert.equal(outcome("empty", { phase: "empty" }), "wait");
  assert.equal(outcome("empty", { phase: "uploaded" }), "reload");
  assert.equal(outcome("importing", { phase: "done" }), "reload");
});

test("a missed answer keeps waiting and a closed wizard is left", () => {
  assert.equal(outcome("importing", null), "wait");
  assert.equal(outcome("importing", {}), "wait");
  assert.equal(outcome("importing", { gone: true }), "leave");
});

test("steps before the current one are done and later ones stay plain", () => {
  assert.equal(stepMark("services", "users"), "is-done");
  assert.equal(stepMark("services", "services"), "is-on");
  assert.equal(stepMark("services", "verify"), "");
  assert.equal(stepMark("", "users"), "");
});

test("an import needs the confirmation and a check of the current options", () => {
  assert.equal(canStart(true, false), true);
  assert.equal(canStart(true, true), false);
  assert.equal(canStart(false, false), false);
});
