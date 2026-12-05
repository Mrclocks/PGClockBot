"use strict";
// Per-asset crypto rate rows: the hidden JSON keeps the saved rules of assets without a row.
const assert = require("node:assert/strict");
const { mergeRules, pendingBadge } = require("../app/web/static/crypto-rates.js");

const saved = JSON.stringify({ USDT: { mode: "manual", manual: "98500" }, BTC: { mode: "api", path: "btc" } });

// A row replaces its asset's rule with what it shows now; blank values are not written.
const merged = JSON.parse(mergeRules(saved, [
  { asset: "USDT", values: { mode: "api", manual: " 98500 ", path: "stats.usdt", url: "", margin: "  " } },
  { asset: "TON", values: { mode: "manual", manual: "240000", decimals: "" } },
]));
assert.deepEqual(merged.USDT, { mode: "api", manual: "98500", path: "stats.usdt" });
assert.deepEqual(merged.TON, { mode: "manual", manual: "240000" });
// A removed wallet's rule stays, so re-adding the wallet brings it back.
assert.deepEqual(merged.BTC, { mode: "api", path: "btc" });

// Broken or non-object saved JSON starts from no rules instead of failing the form.
for (const bad of ["", "{", "[1,2]", "null", "\"USDT\""]) {
  assert.deepEqual(JSON.parse(mergeRules(bad, [{ asset: "USDT", values: { mode: "off" } }])), { USDT: { mode: "off" } });
}
// A row without an asset is ignored.
assert.deepEqual(JSON.parse(mergeRules("{}", [{ asset: "", values: { mode: "manual" } }])), {});

// The badge shows the saved state until another mode is chosen, then the chosen mode.
assert.equal(pendingBadge("off", "off"), null);
assert.equal(pendingBadge("api", "api"), null);
assert.deepEqual(pendingBadge("off", "api"), { className: "badge ok", text: "نرخ از API" });
assert.deepEqual(pendingBadge("api", "off"), { className: "badge neutral", text: "خاموش" });
assert.equal(pendingBadge("off", "bogus"), null);

console.log("crypto_rates.test.cjs ok");
