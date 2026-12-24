"use strict";
// A service staff turned off shows the escaped reason and offers no action on the detail screen.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const context = vm.createContext({ URL, Intl });
for (const file of ["catalog_price.js", "miniapp/core.js", "miniapp/rows.js", "miniapp/render.js"]) {
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../app/web/static", file), "utf8"), context);
}
const { render } = context.PGMini;
const features = { walletPay: true };

const held = render.serviceDetailHtml(
  { id: 7, username: "a1", admin_hold: { reason: "<img src=x>" }, subscription_url: "" }, features,
);
assert.ok(held.includes("توسط مدیریت غیرفعال"), "the hold notice is shown");
assert.ok(held.includes("&lt;img src=x&gt;") && !held.includes("<img src=x>"), "the reason is escaped");
assert.ok(!held.includes('data-action="renew"'), "no renewal on a held service");

const open = render.serviceDetailHtml({ id: 7, username: "a1", subscription_url: "" }, features);
assert.ok(!open.includes("توسط مدیریت غیرفعال"), "no hold notice on an open service");
assert.ok(open.includes("renew"), "an open service still offers renewal");
console.log("Mini App service hold passed");
