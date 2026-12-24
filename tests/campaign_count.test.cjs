"use strict";
const assert = require("node:assert/strict");
const {countUrl} = require("../app/web/static/campaign-count.js");

assert.equal(countUrl("buyers", "30"), "/campaigns?audience=buyers&days=30");
assert.equal(countUrl("a&b", "1"), "/campaigns?audience=a%26b&days=1");
for (const days of ["", "0", "366", "2.5", "x"]) assert.equal(countUrl("buyers", days), "", days);
assert.equal(countUrl("", "30"), "");
console.log("Campaign count: address of one choice passed");
