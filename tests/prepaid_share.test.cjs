// The price next to a sub-representative's volume (prepaid-share.js): amount, texts and the confirm question.
"use strict";

const assert = require("assert");
const { costOf, priceText, questionText, update } = require("../app/web/static/prepaid-share.js");
const { formatInt } = require("../app/web/static/fa-number.js");

const terms = { rate: 1000, paid: 50, balance: 30000, wallet: "کیف پول شما" };

assert.deepStrictEqual(costOf("70", terms), { added: 20, amount: 20000 });
// Nothing below the paid volume, and nothing that is not a whole number, has a price.
for (const gb of ["50", "10", "", "abc", "-80", "1e3", "70.5", null]) {
  assert.deepStrictEqual(costOf(gb, terms), { added: 0, amount: 0 });
}
assert.ok(priceText(costOf("70", terms), terms, formatInt).includes("برگشت ندارد"));
assert.ok(priceText(costOf("90", terms), terms, formatInt).includes("کافی نیست"));
assert.ok(questionText(costOf("70", terms), terms, formatInt).includes("۲۰٬۰۰۰ تومان"));

function element(attributes) {
  const attrs = { ...attributes };
  return {
    attrs, value: "", textContent: "",
    getAttribute: (name) => (name in attrs ? attrs[name] : null),
    setAttribute: (name, value) => { attrs[name] = String(value); },
    removeAttribute: (name) => { delete attrs[name]; },
  };
}

const text = element();
const note = Object.assign(element(), { querySelector: () => text });
const parts = { '[name="gb"]': element(), '[name="expected_amount"]': element(), "[data-prepaid-note]": note };
const form = Object.assign(
  element({ "data-prepaid-rate": "1000", "data-prepaid-paid": "50", "data-prepaid-balance": "30000" }),
  { querySelector: (selector) => parts[selector] }
);

parts['[name="gb"]'].value = "90";
update(form, formatInt);
assert.strictEqual(parts['[name="expected_amount"]'].value, "40000");
assert.ok(form.attrs["data-confirm"]);
assert.strictEqual(note.attrs["data-tone"], "danger");

// Back to what is already paid: no question, no warning, no amount.
parts['[name="gb"]'].value = "50";
update(form, formatInt);
assert.strictEqual(parts['[name="expected_amount"]'].value, "0");
assert.ok(!("data-confirm" in form.attrs) && !("data-tone" in note.attrs));

console.log("prepaid_share tests passed");
