"use strict";
// The Mini App plan list shows a plan's device limit only when the plan sets one.
const assert = require("node:assert/strict");
const { loadMiniApp } = require("./miniapp_env.cjs");

const routes = async () => ({ status: 404, body: { detail: "پیدا نشد" } });
const R = loadMiniApp({ routes }).mini.render;

function planHtml(devices) {
  return R.planOptionsHtml([{ id: 1, name: "پلن", days: 30, gb: 50, devices, price: 1000 }], 1, []);
}

assert.ok(planHtml(2).includes("۵۰ گیگ · ۲ دستگاه"), "a cap is shown in Persian digits");
assert.ok(planHtml(0).includes("دستگاه نامحدود"), "0 is unlimited devices");
for (const devices of [null, undefined, -1, 1.5, "2", "<b>x</b>"]) {
  const html = planHtml(devices);
  assert.ok(!html.includes("دستگاه"), `nothing is shown for ${String(devices)}`);
  assert.ok(!html.includes("<b>x</b>"), "a hostile value never reaches the page");
}
console.log("Mini App plan devices: 3 checks passed");
