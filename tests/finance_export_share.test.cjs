const assert = require("assert");
const fx = require("../app/web/static/finance-export.js");

// The file name comes from the server's header; anything that is not a plain name is not used as one.
assert.strictEqual(fx.filenameFrom('attachment; filename="orders-2026-11-05-2026-12-04.xlsx"'), "orders-2026-11-05-2026-12-04.xlsx");
assert.strictEqual(fx.filenameFrom("attachment; filename=payments.csv"), "payments.csv");
assert.strictEqual(fx.filenameFrom('attachment; filename="../<b>.xlsx"'), "finance-export");
assert.strictEqual(fx.filenameFrom(null), "finance-export");

// Share is used only where files can be shared and the device is a phone or an installed panel.
assert.strictEqual(fx.shouldShare({ canShareFiles: true, coarsePointer: true, standalone: false }), true);
assert.strictEqual(fx.shouldShare({ canShareFiles: true, coarsePointer: false, standalone: true }), true);
assert.strictEqual(fx.shouldShare({ canShareFiles: true, coarsePointer: false, standalone: false }), false);
assert.strictEqual(fx.shouldShare({ canShareFiles: false, coarsePointer: true, standalone: true }), false);

class FakeFile { constructor(parts, name, opts) { this.name = name; this.type = opts.type; } }
assert.strictEqual(fx.canShareFiles({ share() {}, canShare: () => true }, FakeFile), true);
assert.strictEqual(fx.canShareFiles({ share() {}, canShare: () => false }, FakeFile), false);
assert.strictEqual(fx.canShareFiles({ share() {} }, FakeFile), false, "no canShare: text-only share");
assert.strictEqual(fx.canShareFiles({ share() {}, canShare() { throw new TypeError("x"); } }, FakeFile), false);
assert.strictEqual(fx.canShareFiles(undefined, FakeFile), false);

// A file is shared, a refusal shows its reason, and anything else (a login page) goes to the plain download.
assert.strictEqual(fx.classify(200, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"), "file");
assert.strictEqual(fx.classify(200, "text/csv; charset=utf-8"), "file");
assert.strictEqual(fx.classify(400, "application/json"), "refused");
assert.strictEqual(fx.classify(403, "application/json"), "refused");
assert.strictEqual(fx.classify(200, "text/html; charset=utf-8"), "unexpected");
assert.strictEqual(fx.classify(200, "application/json"), "unexpected");
assert.strictEqual(fx.classify(500, "text/plain"), "unexpected");
assert.strictEqual(fx.classify(200, ""), "unexpected");

assert.strictEqual(fx.refusalMessage({ error: "تاریخ پایان باید بعد از تاریخ شروع باشد" }), "تاریخ پایان باید بعد از تاریخ شروع باشد");
assert.strictEqual(fx.refusalMessage({ error: 5 }), "ساخت فایل انجام نشد؛ دوباره تلاش کنید.");
assert.strictEqual(fx.refusalMessage(null), "ساخت فایل انجام نشد؛ دوباره تلاش کنید.");
console.log("finance_export_share.test.cjs ok");
