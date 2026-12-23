/* Pasting a receipt text or picture into «فروش دستی», and the amount a plan fills in. */
const assert = require("node:assert");
const { amountForPlan, factsToFill, readNote, pastedImage } = require("../app/web/static/deposits.js");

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

// A plan writes its price over nothing or over an earlier plan's price, never over what staff typed or a receipt said.
assert.strictEqual(amountForPlan("250000", "", undefined), "250000");
assert.strictEqual(amountForPlan("90000", "250000", "250000"), "90000");
assert.strictEqual(amountForPlan("90000", "240000", "250000"), null);
assert.strictEqual(amountForPlan("0", "", undefined), null);
assert.strictEqual(amountForPlan(null, "", undefined), null);
console.log("deposits form: ok");
