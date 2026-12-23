/* Pasting a receipt text or picture into «بررسی و ثبت واریز». */
const assert = require("node:assert");
const { factsToFill, readNote, pastedImage } = require("../app/web/static/deposits.js");

const facts = { amount: "150000", tracking_number: "123456", card_last4: "", paid_on: "" };

assert.deepStrictEqual(factsToFill(facts, {}, {}), { amount: "150000", tracking_number: "123456" });
// What staff typed is never replaced; what an earlier paste filled is.
assert.deepStrictEqual(factsToFill(facts, { amount: "99", tracking_number: "777" }, { tracking_number: "777" }), {
  tracking_number: "123456",
});
assert.deepStrictEqual(factsToFill(null, { amount: "" }, {}), {});

assert.notStrictEqual(readNote(facts), readNote({}));

const png = { type: "image/png" };
assert.strictEqual(pastedImage({ files: [{ type: "text/html" }, { type: "image/svg+xml" }, png] }), png);
assert.strictEqual(pastedImage({ files: [] }), null);
assert.strictEqual(pastedImage(null), null);
console.log("deposits form: ok");
