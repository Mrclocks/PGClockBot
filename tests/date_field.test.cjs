"use strict";
const assert = require("node:assert/strict");
const {toGregorian, toJalali, monthDays, label, isoOf, normalTime} = require("../app/web/static/date-field.js");

// Every day of forty years agrees with the platform's own Persian calendar, both ways.
const parts = new Intl.DateTimeFormat("en-u-ca-persian-nu-latn", {timeZone: "UTC", year: "numeric", month: "numeric", day: "numeric"});
for (let time = Date.UTC(2000, 0, 1); time < Date.UTC(2040, 0, 1); time += 86400000) {
  const date = new Date(time);
  const own = toJalali(date);
  const expected = Object.fromEntries(parts.formatToParts(date).map((p) => [p.type, Number.parseInt(p.value, 10)]));
  assert.deepEqual([own.jy, own.jm, own.jd], [expected.year ?? expected.relatedYear, expected.month, expected.day], isoOf(date));
  assert.equal(isoOf(toGregorian(own.jy, own.jm, own.jd)), isoOf(date));
}
assert.equal(monthDays(1403, 12), 30);
assert.equal(monthDays(1404, 12), 29);
assert.equal(label("2026-03-21"), "۱ فروردین ۱۴۰۵");
assert.equal(label(""), "");

for (const [typed, value] of [["9:5", "09:05"], ["۰۹:۳۰", "09:30"], ["930", "09:30"], ["7", "07:00"], ["23:59", "23:59"], ["25:00", null], ["12:75", null], ["", null]]) {
  assert.equal(normalTime(typed), value, typed);
}
console.log("Date field: the Persian calendar and typed times passed");
