"use strict";
const assert = require("node:assert/strict");
const { faceHtml } = require("../app/web/static/wheel-face.js");

const face = faceHtml([{ id: 1, label: "<b>جایزه</b>", empty: false }, { id: 2, label: "پوچ", empty: true }], 2);
assert.equal((face.match(/class="wheel-seg /g) || []).length, 2, "one slice for each prize");
assert.ok(!face.includes("<b>"), "a prize's name is text");
assert.ok(face.includes("wheel-pointer"));
assert.ok(faceHtml([{ id: 1, label: "تنها", empty: false }]).includes("wheel-seg"), "one prize fills the wheel");
const typed = faceHtml([{ id: 1, label: "100,000 اعتبار", empty: false }, { id: 2, label: "تخفیف 10%", empty: false }]);
assert.ok(typed.includes("۱۰۰٬۰۰۰ اعتبار") && typed.includes("تخفیف ۱۰٪"), "a prize's figures are Persian however they were typed");
console.log("wheel_face tests passed");
