"use strict";
const assert = require("node:assert/strict");
const { nounOf, arrange, isEmptyText, split, nextOf, labelOf } = require("../app/web/static/row-card.js");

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
assert.deepEqual(parts.rest.map((a) => a.name), ["خاموش", "حذف"], "what hurts is last");
assert.deepEqual(arrange([danger]).buttons, [], "a dangerous action alone is not made the blue button");

const yes = safe("تأیید"), look = safe("بررسی واریز");
assert.deepEqual(split([yes, danger, look]), { decide: [yes, danger], rest: [look] }, "yes and no stand together");
assert.deepEqual(split([]), { decide: [], rest: [] });

assert.equal(nextOf("b", ["a", "b", "c", "d"], ["a", "c", "d"]), "c", "the row that stood after the answered one");
assert.equal(nextOf("b", ["a", "b", "c"], ["a"]), null, "a row that was passed over is not opened again");
assert.equal(nextOf("c", ["a", "b", "c"], ["a", "b", "x"]), "x", "the next page's first row slid in");
assert.equal(labelOf("۲ پیام انتخاب", true), "وضعیت", "the count and the select button are not a fact's name");
assert.equal(labelOf(" # ", false), "شماره");
assert.equal(labelOf(" زمان ", false), "زمان");
console.log("row_card tests passed");
