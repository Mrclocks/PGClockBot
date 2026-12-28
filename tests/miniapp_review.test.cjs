"use strict";
// Mini App receipt review: in-app entry, escaping, receipt photo as a blob, one action per tap, way back.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle, STAFF_NAV, staffDesk } = require("./miniapp_env.cjs");

const HOSTILE = "<img src=x onerror=alert(1)>";
const NAV = {
  admin: STAFF_NAV,
  reseller: STAFF_NAV,
};
const me = (persona) => ({
  persona, nav: NAV[persona], user: { id: 1, name: "a" }, currency: "تومان", panel_base: "https://panel.example.com",
  commerce_allowed: persona !== "admin",
  customer: { wallet: 0, wallet_pay_enabled: false, qr_enabled: false, commerce_allowed: persona !== "admin", home: { service_count: 0, attention: [], recent: [] } },
});
const ops = (canReview) => ({
  stats: {}, today: null, can_review: canReview, ...staffDesk({ pending: 2 }), shop: { bot_username: "shop_bot", active: true },
});
const REASONS = [
  { ref: "s.unreadable", title: "تصویر ناخوانا", customer_text: HOSTILE, confirm: false },
  { ref: "s.fake", title: "رسید جعلی", customer_text: "تأیید نشد", confirm: true },
];
const QUEUE = { total: 2, reasons: REASONS, items: [
  { id: 10, amount: 70000, kind: "topup", order_id: null, plan_name: "", payer: HOSTILE, created_at: null },
  { id: 11, amount: 50000, kind: "order", order_id: 20, plan_name: HOSTILE, payer: "b", created_at: null },
] };

function router(persona, overrides, canReview) {
  return async (method, url, body) => {
    for (const [pattern, handler] of overrides || []) if (pattern.test(method + " " + url)) return handler(body, url);
    if (url === "/api/mini/me") return { status: 200, body: me(persona) };
    if (url === "/api/mini/ops") return { status: 200, body: ops(canReview !== false) };
    if (url === "/api/mini/review") return { status: 200, body: QUEUE };
    if (/\/api\/mini\/review\/\d+\/receipt$/.test(url)) return { status: 200, body: null, blob: new Blob(["jpeg"], { type: "image/jpeg" }) };
    return { status: 404, body: { detail: "پیدا نشد" } };
  };
}

async function boot(persona, overrides, { confirm = true, canReview } = {}) {
  const env = loadMiniApp({ routes: router(persona, overrides, canReview) });
  env.context.Telegram.WebApp.showConfirm = (_message, done) => done(confirm);
  const revoked = [];
  env.context.URL = Object.assign(function () {}, { createObjectURL: () => "blob:receipt-1", revokeObjectURL: (u) => revoked.push(u) });
  env.revoked = revoked;
  env.mini.app.start();
  await settle();
  return env;
}

async function openQueue(env) {
  env.mini.app.go("finance");
  await settle();
}

const posts = (env) => env.calls.filter((c) => c.method === "POST");
const queueReads = (env) => env.calls.filter((c) => c.url === "/api/mini/review").length;

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("pending receipts open in the app when the account may review, else the panel", async () => {
  let env = await boot("admin");
  assert.match(env.element("root").innerHTML, /data-action="finance-tab" data-tab="waiting"/);
  env = await boot("admin", [], { canReview: false });
  const html = env.element("root").innerHTML;
  assert.ok(!html.includes('data-tab="waiting"') && html.includes('data-action="open-panel" data-path="/finance?tab=waiting"'));
});

test("the queue escapes payer and plan names and is part of «مالی»", async () => {
  for (const persona of ["admin", "reseller"]) {
    const env = await boot(persona);
    await openQueue(env);
    const html = env.element("root").innerHTML;
    assert.ok(html.includes("&lt;img") && !html.includes("<img src=x"));
    assert.ok(html.includes('class="row-title" dir="auto">&lt;img'), "payer names keep their own direction (e.g. @username)");
    assert.match(html, /data-tab="waiting" aria-pressed="true"/);
    env.back.handler();
    assert.equal(env.mini.app.state.view, "home");
  }
});

test("a link saved before the redesign still opens its screen, and the window says which receipt it is", async () => {
  const env = await boot("admin");
  await openQueue(env);
  await env.mini.app.ACTIONS["open-review"](trigger({ "data-id": 11 }));
  assert.equal(env.element("sheet-title").textContent, "رسید ۲ از ۲");
  for (const [old, view] of [["review", "finance"], ["desk", "customers"], ["ops", "store"]]) {
    const reopened = loadMiniApp({ routes: router("admin"), hash: "#" + old });
    reopened.mini.app.start();
    await settle();
    assert.equal(reopened.mini.app.state.view, view, old);
  }
});

test("the receipt photo is fetched with initData and shown from a blob URL that is revoked on close", async () => {
  const env = await boot("admin");
  await openQueue(env);
  await env.mini.app.ACTIONS["open-review"](trigger({ "data-id": 10 }));
  const receiptCall = env.calls.find((c) => c.url === "/api/mini/review/10/receipt");
  assert.ok(receiptCall && receiptCall.headers["X-Telegram-Init-Data"]);
  const sheet = env.element("sheet-body").innerHTML;
  assert.ok(sheet.includes('src="blob:receipt-1"'));
  assert.ok(sheet.includes("&lt;img") && !sheet.includes("<img src=x"));
  env.mini.app.closeSheet();
  assert.deepEqual(env.revoked, ["blob:receipt-1"]);
});

test("a text receipt shows its escaped words and never asks for a photo", async () => {
  const env = await boot("admin");
  const html = env.mini.render.reviewSheetHtml({ id: 10, amount: 1, texts: ["<img src=y>"], has_photo: false }, "", "");
  assert.ok(html.includes("&lt;img src=y&gt;") && !html.includes("<img") && html.includes("عکس ندارد"));
});

test("only a blob: URL is ever used as the photo source", async () => {
  const env = await boot("admin");
  env.context.URL.createObjectURL = () => "javascript:alert(1)";
  await openQueue(env);
  await env.mini.app.ACTIONS["open-review"](trigger({ "data-id": 10 }));
  assert.ok(!env.element("sheet-body").innerHTML.includes("javascript:"));
});

test("a failed photo shows a safe message and keeps the actions", async () => {
  const env = await boot("admin", [[/GET \/api\/mini\/review\/10\/receipt/, () => ({ status: 400, body: { detail: "دریافت رسید از تلگرام ناموفق بود" } })]]);
  await openQueue(env);
  await env.mini.app.ACTIONS["open-review"](trigger({ "data-id": 10 }));
  const sheet = env.element("sheet-body").innerHTML;
  assert.ok(sheet.includes("دریافت رسید از تلگرام ناموفق بود") && !sheet.includes("<img class"));
  assert.ok(sheet.includes('data-action="review-approve"'));
});

test("approval needs confirmation, posts once per double tap and reloads the queue", async () => {
  let env = await boot("admin", [], { confirm: false });
  await openQueue(env);
  await env.mini.app.ACTIONS["review-approve"](trigger({ "data-id": 10 }));
  assert.equal(posts(env).length, 0);
  let open;
  const pending = new Promise((resolve) => { open = resolve; });
  env = await boot("admin", [[/POST \/api\/mini\/review\/10\/approve/, async () => { await pending; return { status: 200, body: { ok: true, message: "تأیید شد" } }; }]]);
  await openQueue(env);
  const t = trigger({ "data-id": 10 });
  const a = env.mini.app.ACTIONS["review-approve"](t);
  const b = env.mini.app.ACTIONS["review-approve"](t);
  await settle();
  open();
  await Promise.all([a, b]);
  await settle();
  assert.equal(posts(env).length, 1);
  assert.equal(queueReads(env), 2);
  await env.mini.app.ACTIONS["review-approve"](trigger({ "data-id": 99 }));
  assert.equal(posts(env).length, 1, "ids outside the loaded queue are never posted");
});

test("a lost answer is never retried; the queue is read again", async () => {
  const env = await boot("admin", [[/POST \/api\/mini\/review\/11\/reject/, () => { throw new Error("network"); }]]);
  await openQueue(env);
  env.mini.app.ACTIONS["review-reject"](trigger({ "data-id": 11 }));
  await env.mini.app.ACTIONS["review-reject-with"](trigger({ "data-id": 11, "data-ref": "s.unreadable" }));
  await settle();
  assert.equal(posts(env).length, 1);
  assert.equal(queueReads(env), 2);
});

test("closing the reasons goes back to the receipt, closing the receipt closes the window", async () => {
  const env = await boot("admin");
  await openQueue(env);
  await env.mini.app.ACTIONS["open-review"](trigger({ "data-id": 11 }));
  env.mini.app.ACTIONS["review-reject"](trigger({ "data-id": 11 }));
  assert.equal(env.element("sheet-title").textContent, "علت رد رسید");
  env.back.handler();
  await settle();
  assert.equal(env.element("sheet-title").textContent, "رسید ۲ از ۲");
  env.mini.app.ACTIONS["close-sheet"](trigger({}));
  assert.equal(env.mini.app.state.sheet, null);
});

test("rejecting asks for a reason first, sends that reason and escapes the shop's texts", async () => {
  const bodies = [];
  const asked = [];
  const env = await boot("admin", [[/POST \/api\/mini\/review\/11\/reject/, (body) => { bodies.push(body); return { status: 200, body: { ok: true, message: "رد شد" } }; }]]);
  env.context.Telegram.WebApp.showConfirm = (message, done) => { asked.push(message); done(true); };
  await openQueue(env);
  env.mini.app.ACTIONS["review-reject"](trigger({ "data-id": 11 }));
  const sheet = env.element("sheet-body").innerHTML;
  assert.equal(posts(env).length, 0);
  assert.ok(sheet.includes('data-ref="s.fake"') && sheet.includes("&lt;img") && !sheet.includes("<img src=x"));
  await env.mini.app.ACTIONS["review-reject-with"](trigger({ "data-id": 11, "data-ref": "c.999" }));
  assert.equal(posts(env).length, 0, "a reason outside the loaded list is never posted");
  await env.mini.app.ACTIONS["review-reject-with"](trigger({ "data-id": 11, "data-ref": "s.fake" }));
  await settle();
  assert.equal(JSON.parse(JSON.stringify(typeof bodies[0] === "string" ? JSON.parse(bodies[0]) : bodies[0])).reason, "s.fake");
  assert.match(asked[0], /سابقهٔ مشتری/);
});

(async () => {
  for (const [name, fn] of tests) {
    try { await fn(); } catch (err) { console.error("FAILED:", name); throw err; }
  }
  console.log(`Mini App receipt review: ${tests.length} checks passed`);
})().catch((err) => { console.error(err); process.exitCode = 1; });
