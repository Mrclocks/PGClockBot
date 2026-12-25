"use strict";
// Where the header's back arrow leads after each way of moving between pages.
const assert = require("node:assert/strict");
const { cleanHref, follow } = require("../app/web/static/page-trail.js");

const page = (href, title, back = "") => ({ path: href.split("?")[0], href, title, back });
const tools = page("/tools", "ابزار", "/panel-settings");
const settings = page("/panel-settings", "تنظیمات");
const finance = page("/finance?tab=orders", "مالی");
const financeList = page("/finance?tab=orders&settings=list", "تنظیمات مالی", "/finance?tab=orders");
const cleanup = page("/finance?tab=orders&settings=cleanup", "پاکسازی", "/finance?tab=orders&settings=list");
const walk = (...steps) => steps.reduce((trail, [to, step = ""]) => follow(trail, to, step), []);
const backOf = (trail) => (trail.length > 1 ? trail[trail.length - 2].href : "the usual parent");

// The same page leads back to wherever it was opened from.
assert.equal(backOf(walk([settings], [tools], [cleanup])), tools.href);
assert.equal(backOf(walk([finance], [financeList], [cleanup])), financeList.href);
// Saving it, or coming back to it, changes nothing.
assert.equal(backOf(walk([settings], [tools], [cleanup], [cleanup, "form"], [{ ...cleanup, title: "نام تازه" }, "form"])), tools.href);
assert.deepEqual(walk([settings], [tools], [cleanup], [tools, "up"]), [settings, tools]);
// The menu starts afresh, and so does a page without an arrow.
assert.equal(backOf(walk([finance], [tools, "menu"])), "the usual parent");
assert.deepEqual(walk([settings], [tools], [finance]), [finance]);
// Up from a page opened by the menu never comes back to it as a step.
assert.deepEqual(walk([cleanup, "menu"], [financeList, "up"]), [financeList]);
// A tab beside the page takes its place.
const plans = page("/plans", "پلن‌ها", "/store"), packs = page("/plans?tab=packs", "بسته‌ها", "/store"), store = page("/store", "فروشگاه");
assert.equal(backOf(walk([store], [plans], [packs, "strip"])), store.href);
// The form that made a thing is not a step back; the list it was made on is.
const deposits = page("/deposits", "واریزها", "/finance"), form = page("/deposits/new", "فروش دستی", "/deposits"), one = page("/deposits/5", "واریز ۵", "/deposits");
assert.equal(backOf(walk([finance], [deposits], [form], [one, "form"])), deposits.href);
assert.equal(backOf(walk([finance], [deposits], [one, "form"])), deposits.href);

assert.equal(cleanHref({ href: "https://x.test/tools?tab=a&ok=1&err=%3Cb%3E&page=2#top" }), "/tools?tab=a&page=2");
