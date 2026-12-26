"use strict";
const assert = require("node:assert/strict");
const { digitsOf, bankOf, inFours, parse, problemOf, withCard } = require("../app/web/static/bank-cards.js");

assert.equal(digitsOf("۶۰۳۷-9912 ٣٤٥٦ 7890"), "6037991234567890", "Persian and Arabic digits are kept");
assert.equal(inFours("6037991234567890"), "6037 9912 3456 7890");
assert.equal(bankOf("6037991234567890"), "بانک ملی");
assert.equal(bankOf("6277601234567890"), "پست بانک", "a name that has «بانک» does not get it twice");
assert.equal(bankOf("1111111111111111"), "کارت بانکی");

assert.deepEqual(parse("not json"), []);
assert.deepEqual(parse('{"a":1}'), []);
assert.deepEqual(parse('[null, 3, {"id":"a","number":"1"},{"card_number":"2"}]').map((c) => [c.id, c.number]), [["a", "1"], ["card1", "2"]], "an old list is read too");

const cards = [{ id: "a", number: "6037991234567890", enabled: false }, { id: "b", number: "6104331234567890" }];
assert.notEqual(problemOf(cards, { id: "c", number: "603799" }), "");
assert.notEqual(problemOf(cards, { id: "c", number: "6037991234567890" }), "", "one card is not kept twice");
assert.equal(problemOf(cards, { id: "a", number: "6037991234567890" }), "", "a card is not its own twin");

const old = [{ id: "o", number: "12345678" }];
assert.equal(problemOf(old, { id: "o", number: "12345678", enabled: false }), "", "a card with an old short number can be switched off");
assert.notEqual(problemOf(old, { id: "o", number: "123456789" }), "", "but not changed to another wrong number");
assert.notEqual(problemOf([], { id: "n", number: digitsOf("120570000000000000000001") }), "", "a longer number is refused, not cut");

const changed = withCard(cards, { id: "b", number: "6104331234567891" });
assert.deepEqual(changed.map((c) => [c.id, c.sort]), [["a", 0], ["b", 1]]);
assert.equal(changed[0].enabled, false, "another card keeps its switch");
assert.deepEqual(withCard(cards, { id: "c", number: "5022291234567890" }).map((c) => c.id), ["a", "b", "c"]);
console.log("bank_cards tests passed");
