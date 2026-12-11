"use strict";
const assert = require("node:assert/strict");
const page = require("../app/web/static/backup-restore.js");

assert.deepEqual(page.levelInfo("block"), { tone: "danger", label: "مانع" });
assert.equal(page.levelInfo("ok").tone, "ok");
assert.equal(page.levelInfo("<script>").tone, "neutral");

const ready = { can_restore: true };
assert.equal(page.canStart(ready, " ریستور ", "ریستور"), true);
assert.equal(page.canStart(ready, "restore", "ریستور"), false);
assert.equal(page.canStart({ can_restore: false }, "ریستور", "ریستور"), false);
assert.equal(page.canStart(null, "ریستور", "ریستور"), false);
assert.equal(page.canStart(ready, "", ""), false);

const rows = page.factRows({ created_at_label: "۱ دی", app_version: "1.2.0", size_label: "۱۰ MB", include_env: true, public_host: "panel.example.com", note: "" });
assert.deepEqual(rows.map((row) => row[0]), ["تاریخ ساخت", "نسخهٔ پنل", "حجم", "فایل .env", "دامنهٔ پنل"]);
assert.equal(rows[1][1], "v1.2.0");
assert.equal(rows[4][2], true);
assert.deepEqual(page.factRows(null), []);
assert.equal(page.factRows({ include_env: false, note: "<b>x</b>" }).pop()[1], "<b>x</b>");

assert.equal(page.channelLabel("dev"), "توسعه");
assert.equal(page.channelLabel("nope"), "پایدار");

assert.equal(page.stepState("db", "tools"), "done");
assert.equal(page.stepState("db", "db"), "current");
assert.equal(page.stepState("db", "restart"), "");
assert.equal(page.stepState("", "db"), "");
assert.equal(page.faDigits(42), "۴۲");
assert.equal(page.parseJson("<html>403</html>"), null);
assert.equal(page.parseJson(""), null);
assert.deepEqual(page.parseJson("{\"ok\":true}"), { ok: true });
console.log("backup_restore_page tests passed");
