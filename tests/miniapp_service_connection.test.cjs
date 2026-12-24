"use strict";
// Mini App service detail: the connection tiles appear only when reported, and the client name is escaped.
const assert = require("node:assert/strict");
const { loadMiniApp } = require("./miniapp_env.cjs");

const HOSTILE = "<img src=x onerror=alert(1)>";

function service(extra) {
  return { id: 7, username: "svc-7", status: "active", status_fa: "فعال", traffic: "1 از 10 گیگ", traffic_pct: 10,
    online_at: "2026-12-01T10:00:00+00:00", subscription_url: "", is_cancelled: false, cancellation_pending: false,
    controls: {}, ...(extra || {}) };
}

function render() {
  return loadMiniApp({ routes: async () => ({ status: 404, body: {} }), telegram: false }).mini.render;
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("the connection tiles are shown when the panel reported them", () => {
  const html = render().serviceDetailHtml(service({
    sub_updated_at: "2026-12-02T08:00:00+00:00", client_app: "v2rayNG", first_connected_at: "2026-11-20T09:00:00+00:00",
  }), {});
  assert.ok(html.includes("آخرین آپدیت اشتراک"));
  assert.ok(html.includes("v2rayNG"));
  assert.ok(html.includes("اولین اتصال"));
});

test("missing connection facts add no empty tiles", () => {
  const html = render().serviceDetailHtml(service({ sub_updated_at: null, client_app: null, first_connected_at: null }), {});
  assert.ok(html.includes("آخرین اتصال"));
  assert.ok(!html.includes("آخرین آپدیت اشتراک"));
  assert.ok(!html.includes(">برنامه</span>"));
  assert.ok(!html.includes("اولین اتصال"));
});

test("a service the panel said nothing about shows its error, not a page of dashes", () => {
  const unknown = service({ status: "—", status_fa: "—", traffic: "—", traffic_pct: null, traffic_left: "—", expire: "—",
    online_at: null, error: "x", error_message: "لینک ثبت نشده" });
  const { serviceDetailHtml, serviceRowHtml } = render();
  const card = serviceDetailHtml(unknown, {}).split("</section>")[0];
  assert.ok(card.includes("لینک ثبت نشده") && serviceDetailHtml(unknown, {}).includes("نامعلوم"));
  for (const html of [card, serviceRowHtml(unknown)]) assert.ok(!html.includes("—"), html);
  assert.ok(!card.includes("left-bar") && !card.includes("نامحدود"));
});

test("an unlimited service still says how much was used", () => {
  const html = render().serviceDetailHtml(service({ traffic: "210 گیگ", traffic_pct: null, traffic_left: "" }), {});
  assert.match(html, /حجم مانده[^]*نامحدود[^]*>مصرف<[^]*۲۱۰ گیگ/);
});

test("a hostile client name is escaped", () => {
  const html = render().serviceDetailHtml(service({ client_app: HOSTILE }), {});
  assert.ok(!html.includes(HOSTILE));
  assert.ok(html.includes("&lt;img"));
});

(async () => {
  for (const [name, fn] of tests) {
    await fn();
    console.log("ok -", name);
  }
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
