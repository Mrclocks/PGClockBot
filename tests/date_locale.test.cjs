"use strict";
const assert = require("node:assert/strict");

function withCalendar(calendar, run) {
  global.document = {documentElement: {getAttribute: (name) => (name === "data-calendar" ? calendar : null)}};
  try {
    delete require.cache[require.resolve("../app/web/static/fa-number.js")];
    run(require("../app/web/static/fa-number.js"));
  } finally {
    delete global.document;
  }
}

const moment = new Date(Date.UTC(2026, 11, 1, 10, 0));
const dayOf = (locale) => new Intl.DateTimeFormat(locale + "-nu-latn", {timeZone: "Asia/Tehran", day: "numeric"}).format(moment);

withCalendar(null, ({dateLocale}) => {
  assert.equal(dateLocale(), "fa-IR-u-ca-persian");
  assert.equal(dayOf(dateLocale()), "10");
});
withCalendar("persian", ({dateLocale}) => assert.equal(dateLocale(), "fa-IR-u-ca-persian"));
withCalendar("gregory", ({dateLocale}) => {
  assert.equal(dateLocale(), "fa-IR-u-ca-gregory");
  assert.equal(dayOf(dateLocale()), "1");
});
// Anything else the page might carry falls back to the Jalali calendar.
withCalendar("<script>", ({dateLocale}) => assert.equal(dateLocale(), "fa-IR-u-ca-persian"));
console.log("Browser date locale: Jalali by default, Gregorian only when the page says so passed");
