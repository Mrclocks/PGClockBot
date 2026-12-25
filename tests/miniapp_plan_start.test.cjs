"use strict";
// The Mini App plan list says when a plan's period starts at the first connection.
const assert = require("node:assert/strict");
const { loadMiniApp } = require("./miniapp_env.cjs");

const routes = async () => ({ status: 404, body: { detail: "پیدا نشد" } });
const R = loadMiniApp({ routes }).mini.render;

function planHtml(startsOnConnect) {
  return R.planOptionsHtml([{ id: 1, name: "پلن", days: 30, gb: 50, starts_on_connect: startsOnConnect, price: 1000 }], 1, []);
}

assert.ok(planHtml(true).includes("۵۰ گیگ · شروع از اولین اتصال"), "a first-connection plan says so after its volume");
for (const value of [false, null, undefined, 1, "true", "<b>x</b>"]) {
  const html = planHtml(value);
  assert.ok(!html.includes("اولین اتصال"), `nothing is shown for ${String(value)}`);
  assert.ok(!html.includes("<b>x</b>"), "a hostile value never reaches the page");
}
console.log("Mini App plan start: 2 checks passed");
