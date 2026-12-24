"use strict";
const assert = require("node:assert/strict");
const { nounOf, arrange, isEmptyText } = require("../app/web/static/row-card.js");

assert.equal(nounOf("۱۱۶ سفارش"), "سفارش");
assert.equal(nounOf(" ۷ از ۵۳ کاربر "), "کاربر", "the filtered count names the same thing");
assert.equal(nounOf("1,204 تیکت"), "تیکت");
assert.equal(nounOf("۲ درخواست باز"), "درخواست باز");
assert.equal(nounOf(null), "");

assert.ok(["", "  ", "—", "-", null, undefined].every(isEmptyText));
assert.ok(!["۰", "0", "خاموش"].some(isEmptyText), "zero is a figure, not an empty cell");

const safe = (name) => ({ name, isDanger: false });
const danger = { name: "حذف", isDanger: true };
const parts = arrange([danger, safe("ویرایش"), safe("کپی"), safe("خاموش")]);
assert.deepEqual(parts.buttons.map((a) => a.name), ["ویرایش", "کپی"], "two buttons at most, never a dangerous one");
assert.deepEqual(parts.rows.map((a) => a.name), ["خاموش"]);
assert.deepEqual(parts.danger, [danger], "what hurts is last");
assert.deepEqual(arrange([danger]).buttons, [], "a dangerous action alone is not made the blue button");
console.log("row_card tests passed");
