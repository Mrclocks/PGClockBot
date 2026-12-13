"use strict";
// Online gateway rows: each provider shows only its own fields, through the dependent-field rule.
const assert = require("node:assert/strict");
const fields = require("../app/web/static/psp-fields.js");
const { showWhenMatches } = require("../app/web/static/panel-ds.js");

const SPECIFIC = ["merchant", "api_key", "sandbox", "pay_url", "request_method", "webhook_secret", "blupal_url", "variza_url"];
const shownFor = (provider) => SPECIFIC.filter((field) => fields.isShown(field, provider));

assert.deepEqual(shownFor("zarinpal"), ["merchant", "sandbox"]);
assert.deepEqual(shownFor("blupal"), ["api_key", "blupal_url"]);
assert.deepEqual(shownFor("sunpay"), ["api_key", "pay_url", "request_method"]);
assert.deepEqual(shownFor("tonpays"), ["api_key", "webhook_secret"]);
assert.deepEqual(shownFor("tetraminator"), ["api_key"]);
assert.deepEqual(shownFor("aqayepardakht"), ["api_key", "sandbox"]);
assert.deepEqual(shownFor("abangateway"), ["api_key", "webhook_secret"]);
assert.deepEqual(shownFor("nowpayments"), ["api_key", "webhook_secret"]);
assert.deepEqual(shownFor("cubepay"), ["api_key"]);
assert.deepEqual(shownFor("variza"), ["api_key", "webhook_secret", "variza_url"]);
assert.deepEqual(shownFor("atlaspay"), ["api_key"]);
assert.deepEqual(shownFor("mock"), []);
// Shared fields show for every provider.
for (const [provider] of fields.PROVIDERS) {
  assert.equal(fields.isShown("name", provider), true);
  assert.equal(fields.isShown("enabled", provider), true);
}
// An unknown saved provider falls back to the first one instead of showing nothing.
assert.equal(fields.knownProvider("bogus"), "zarinpal");
assert.deepEqual(shownFor("bogus"), ["merchant", "sandbox"]);

// Row ids come from storage: the select id keeps only selector-safe characters.
assert.equal(fields.providerSelectId("a1:b c\"d"), "psp-provider-a1-b-c-d");

// The attributes start hidden for other providers and follow the select through panel-ds.js.
const attrs = fields.showWhenAttrs("webhook_secret", "row1", "zarinpal");
assert.equal(attrs, ' data-ds-show-when="#psp-provider-row1:tonpays,abangateway,nowpayments,variza" hidden');
assert.equal(
  fields.showWhenAttrs("webhook_secret", "row1", "tonpays"),
  ' data-ds-show-when="#psp-provider-row1:tonpays,abangateway,nowpayments,variza"',
);
assert.equal(fields.showWhenAttrs("name", "row1", "sunpay"), "");
const rule = attrs.match(/data-ds-show-when="([^"]+)"/)[1];
assert.equal(showWhenMatches(rule, "tonpays"), true);
assert.equal(showWhenMatches(rule, "nowpayments"), true);
assert.equal(showWhenMatches(rule, "sunpay"), false);
const keyRule = fields.showWhenAttrs("api_key", "row1", "sunpay").match(/data-ds-show-when="([^"]+)"/)[1];
assert.equal(showWhenMatches(keyRule, "sunpay"), true);
assert.equal(showWhenMatches(keyRule, "tonpays"), true);
assert.equal(showWhenMatches(keyRule, "zarinpal"), false);

// Each provider note has text and shows only for its own provider.
assert.deepEqual(Object.keys(fields.NOTES).sort(), [
  "note_abangateway", "note_aqayepardakht", "note_blupal", "note_cubepay", "note_nowpayments", "note_tetraminator",
  "note_variza",
]);
for (const [provider] of fields.PROVIDERS) {
  const notes = Object.keys(fields.NOTES).filter((key) => fields.isShown(key, provider));
  const hasNote = ["blupal", "tetraminator", "aqayepardakht", "abangateway", "nowpayments", "cubepay", "variza"]
    .includes(provider);
  assert.deepEqual(notes, hasNote ? ["note_" + provider] : []);
}
assert.match(fields.NOTES.note_nowpayments, /USDT/);
assert.match(fields.NOTES.note_cubepay, /HTTPS/);
assert.match(fields.NOTES.note_variza, /Webhook Secret/);
assert.match(fields.NOTES.note_blupal, /blu_live_/);

console.log("psp_fields.test.cjs ok");
