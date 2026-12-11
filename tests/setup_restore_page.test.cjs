"use strict";
const assert = require("node:assert/strict");
const page = require("../app/web/static/setup-restore.js");

assert.equal(page.outcome({ state: "running" }), "progress");
assert.equal(page.outcome({ state: "running", awaiting_restart: true }), "restart");
assert.equal(page.outcome(null), "restart");
assert.equal(page.outcome({ state: "error" }), "failed");
assert.equal(page.outcome({ state: "idle", restart_required: true }), "failed");
assert.equal(page.outcome({ state: "idle" }), "restart");
assert.equal(page.outcome({ state: "idle", finish: { complete: true, target: "/login" } }), "done");
assert.equal(page.outcome({ state: "idle", finish: { complete: false, target: "/setup?step=2" } }), "continue");

assert.equal(page.safeTarget("/login?restarting=1", "/x"), "/login?restarting=1");
assert.equal(page.safeTarget("https://panel.example.com/login", "/x"), "https://panel.example.com/login");
assert.equal(page.safeTarget("javascript:alert(1)", "/login"), "/login");
assert.equal(page.safeTarget("//evil.example/login", "/login"), "/login");
assert.equal(page.safeTarget("", "/login"), "/login");

assert.equal(page.stepMark("db", "safety"), "is-done");
assert.equal(page.stepMark("db", "db"), "is-on");
assert.equal(page.stepMark("db", "uploads"), "");
console.log("setup_restore_page tests passed");
