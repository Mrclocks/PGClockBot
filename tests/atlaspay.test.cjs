"use strict";
const assert = require("node:assert/strict");
require("../app/web/static/miniapp/core.js");
require("../app/web/static/miniapp/rows.js");
require("../app/web/static/wheel-face.js");
require("../app/web/static/bank-names.js");
require("../app/web/static/miniapp/render.js");

const topup = {
  method: "psp", payment_id: 5, settlement_id: 7, amount: 100000,
  atlas_total: 109739, atlas_card: "1234567812345678", note: "Ali <bank>",
  checkout_url: "https://t.me/atlaspaybot/pay?startapp=order_58_private",
  atlas_receipt_url: "https://t.me/atlaspaybot?start=r_58_private",
};
const html = globalThis.PGMini.render.topupPayHtml(topup);
assert.match(html, /۱۰۹٬۷۳۹/);
// The card to pay to is drawn above the figures card, its number in fours; a touch copies it.
assert.match(html, /class="bank-card"[^]*1234 5678 1234 5678[^]*class="card list-card"[^]*مبلغ[^]*۱۰۹٬۷۳۹/);
assert.match(html, /data-action="copy-value" data-value="1234567812345678"/);
assert.match(html, /Ali &lt;bank&gt;/);
assert.match(html, /data-action="atlas-receipt"/);
assert.match(html, /data-action="check-topup"/);
assert.doesNotMatch(html, /private|receipt-form/);
delete topup.atlas_receipt_url;
assert.doesNotMatch(globalThis.PGMini.render.topupPayHtml(topup), /atlas-receipt/);
