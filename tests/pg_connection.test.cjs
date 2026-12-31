"use strict";
// PasarGuard connection fields: the web port clash warning and the one-sign-in-method rule.
const assert = require("node:assert/strict");
const {pgUrlPort, portClashes, isUnusedSecret, warningBox} = require("../app/web/static/pg-connection.js");

assert.equal(pgUrlPort("https://panel.example.com:8443/base"), 8443);
assert.equal(pgUrlPort("https://panel.example.com"), 443, "https without a port is 443");
assert.equal(pgUrlPort("http://203.0.113.7/base"), 80, "http without a port is 80");
assert.equal(pgUrlPort("  https://panel.example.com:2096  "), 2096);
assert.equal(pgUrlPort(""), null);
assert.equal(pgUrlPort("panel.example.com:8443"), null, "an address without a scheme is not guessed");
assert.equal(pgUrlPort("not a url"), null);

assert.equal(portClashes("8443", "https://panel.example.com:8443"), true);
assert.equal(portClashes(443, "https://panel.example.com"), true);
assert.equal(portClashes("9000", "https://panel.example.com:8443"), false);
assert.equal(portClashes("", "https://panel.example.com:8443"), false, "an empty port is not a clash");
assert.equal(portClashes("8443", ""), false, "no address yet means no warning");

assert.equal(isUnusedSecret("password", "api_key"), true, "with an API key the password is not sent");
assert.equal(isUnusedSecret("api_key", "password"), true, "with a password the API key is not sent");
assert.equal(isUnusedSecret("api_key", "api_key"), false);
assert.equal(warningBox("same_port"), "[data-pg-port-warn]");
assert.equal(warningBox("other_panel"), "[data-pg-panel-warn]", "another panel has its own confirmation");
assert.equal(warningBox(undefined), null, "an ordinary error opens no confirmation");
assert.equal(warningBox("toString"), null);
console.log("pg_connection tests passed");
