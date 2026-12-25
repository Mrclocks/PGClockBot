"use strict";
const assert = require("node:assert/strict");
const { sectionTitle, returnAddress, CARD_OWN_MODALS } = require("../app/web/static/user-card-actions.js");

assert.equal(sectionTitle("پرداخت ۱۲"), "اقدام‌های پرداخت ۱۲");
assert.equal(sectionTitle("  "), "اقدام‌های این ردیف", "a row without a label gets the generic title");
assert.equal(sectionTitle(null), "اقدام‌های این ردیف");
assert.equal(sectionTitle("<b>x</b>"), "اقدام‌های <b>x</b>", "the label is plain text for textContent");
for (const own of ["modal-user-card", "modal-user-message", "modal-user-edit", "modal-reseller-edit"]) {
  assert.ok(CARD_OWN_MODALS.includes(own), `${own} is never copied: the card already has it`);
}
// An action of the card comes back to the same filter, order and page, without the last answer.
assert.equal(
  returnAddress("https://panel.example/users?filter=blocked&sort=e&page=2&ok=done&uid=7&edit=7#user-7"),
  "/users?filter=blocked&sort=e&page=2"
);
assert.equal(returnAddress("https://panel.example/finance"), "/finance");
console.log("user_card_actions tests passed");
