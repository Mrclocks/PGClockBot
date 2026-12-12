"use strict";
// The setup wizard's PasarGuard step: the web port clash warning and the one-sign-in-method rule.
const assert = require("node:assert/strict");
const {pgUrlPort, portClashes, unusedSecretName} = require("../app/web/static/setup-connection.js");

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

assert.equal(unusedSecretName("api_key"), "pg_password", "with an API key the password is not sent");
assert.equal(unusedSecretName("password"), "pg_api_key", "with a password the API key is not sent");
console.log("setup_connection tests passed");
