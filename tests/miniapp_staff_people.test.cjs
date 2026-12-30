"use strict";
// Customers, services, orders and payments of the staff's Mini App: what is escaped, how windows go back one step, and
// that one change is counted once however often its request is sent.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle, STAFF_NAV, staffDesk } = require("./miniapp_env.cjs");

const HOSTILE = '<img src=x onerror="1">';
const FULL = { orders: true, wallet: true, points: true, block: true, disable: true, message: true, assign: true };

const card = (over) => ({
  id: 5, name: HOSTILE, telegram_id: "700", username: "ali", joined: "1405/10/01", tags: [{ label: HOSTILE, tone: "danger", kind: "" }],
  wallet: 1000, points: 3, paid_total: 0, paid_count: 0, state: { blocked: false, held: false },
  services: [{ id: 9, plan: HOSTILE, name: "svc_9", detail: "", value: "۲ روز", tone: "warn" }], rights: FULL, ...(over || {}),
});
const service = {
  id: 9, username: "svc_9", plan_name: HOSTILE, plan_days: 30, status: "active", customer: { id: 5, name: HOSTILE }, hold: null,
  subscription_url: "javascript:alert(1)", rights: { renew: true, change: true, plan: true, hold: true, release: false },
};
const payment = { id: 20, name: HOSTILE, customer_id: 5, tags: [], amount: 500, subject: HOSTILE, status: "تأییدشده", tone: "", method: "کارت", can_void: true, is_topup: false, note: HOSTILE };
const people = (items, over) => ({
  items, total: items.length, page: 1, has_more: false, filter: "", color: "", sort: "urgent",
  filters: [{ id: "", label: "همه", count: 1 }, { id: "blocked", label: "مسدود", count: 0 }], colors: [], sorts: [{ id: "urgent", label: "فوری‌ترین" }], ...(over || {}),
});
const row = { id: 5, name: HOSTILE, tags: [{ label: "مسدود", tone: "danger", kind: "" }], detail: HOSTILE, value: "۲ روز", tone: "warn" };

function me(persona) {
  return { persona, name: "A", currency: "تومان", shop: null, sections: [], theme: { accent: "", accent_fg: "" }, nav: STAFF_NAV,
    customer: { wallet: 0, wallet_pay_enabled: false, qr_enabled: false, commerce_allowed: false, home: { service_count: 0, attention: [], recent: [] } } };
}

async function boot({ overrides = [], rights, confirm = true } = {}) {
  const calls = [];
  const env = loadMiniApp({ routes: async (method, url, body) => {
    calls.push([method, url, body]);
    for (const [pattern, handler] of overrides) if (pattern.test(method + " " + url)) return handler(body, url);
    if (url === "/api/mini/me") return { status: 200, body: me("admin") };
    if (url === "/api/mini/ops") {
      const desk = staffDesk({ pending: 1 });
      return { status: 200, body: { stats: {}, can_review: true, can_tickets: true, ...desk, rights: rights || desk.rights, shop: { active: true } } };
    }
    if (method === "POST") return { status: 200, body: { ok: true, changed: true } };
    if (url.startsWith("/api/mini/staff/customers/5")) return { status: 200, body: card() };
    if (url.startsWith("/api/mini/staff/customers")) return { status: 200, body: people([row]) };
    if (url.startsWith("/api/mini/staff/services/9")) return { status: 200, body: service };
    if (url.startsWith("/api/mini/staff/payments")) return { status: 200, body: { items: [payment], has_more: false } };
    if (url.startsWith("/api/mini/staff/orders")) return { status: 200, body: { items: [{ ...payment, id: 30 }], has_more: false } };
    return { status: 404, body: { detail: "پیدا نشد" } };
  } });
  env.context.Telegram.WebApp.showConfirm = (_message, done) => done(confirm);
  env.mini.app.start();
  await settle();
  return { env, calls, act: async (name, attrs = {}) => {
    const result = env.mini.app.ACTIONS[name](trigger(attrs));
    await settle();
    return result;
  } };
}

const posts = (calls) => calls.filter(([method]) => method === "POST");
const type = (env, name, value) => env.dispatch("input", { ...trigger({ "data-input": "staff-form" }), name, value });
function form(name) {
  const button = trigger({});
  return { getAttribute: (key) => (key === "data-form" ? name : null), querySelector: () => button, elements: {} };
}
async function submit(env, name) {
  env.mini.app.submitForm(form(name));
  await settle();
}
const isSafe = (html) => html.includes("&lt;img") && !html.includes("<img src=x") && !html.includes('href="javascript');

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("names, plans, tags and notes written by customers are escaped in every list and window", async () => {
  const { env, act } = await boot();
  env.mini.app.go("customers");
  await settle();
  assert.ok(isSafe(env.element("root").innerHTML));
  await act("staff-customer", { "data-id": 5 });
  assert.ok(isSafe(env.element("sheet-body").innerHTML));
  await act("staff-service", { "data-id": 9 });
  const html = env.element("sheet-body").innerHTML;
  assert.ok(isSafe(html) && !html.includes("javascript:"), "a link that is not a web address is not offered");
  env.mini.app.closeSheet();
  await act("finance-tab", { "data-tab": "payments" });
  assert.ok(isSafe(env.element("root").innerHTML));
  await act("staff-payment", { "data-id": 20 });
  assert.ok(isSafe(env.element("sheet-body").innerHTML));
});

test("closing a window goes back to the one it was opened from, one step at a time", async () => {
  const { env, act } = await boot();
  env.mini.app.go("customers");
  await settle();
  await act("staff-customer", { "data-id": 5 });
  await act("staff-service", { "data-id": 9 });
  await act("staff-renew", { "data-id": 9 });
  const title = () => env.element("sheet-title").textContent;
  assert.equal(title(), "تمدید سرویس");
  await act("close-sheet");
  assert.equal(title(), "سرویس");
  env.back.handler();
  await settle();
  assert.equal(title(), "اطلاعات کاربر");
  await act("close-sheet");
  assert.equal(env.mini.app.state.sheet, null);
});

test("a wallet change whose answer was lost is sent again with the same key; a new change has a new one", async () => {
  let lost = true;
  const { env, calls, act } = await boot({ overrides: [[/POST .*\/wallet/, () => {
    if (lost) throw new Error("network");
    return { status: 200, body: { ok: true, changed: false } };
  }]] });
  await act("staff-customer", { "data-id": 5 });
  await act("staff-wallet", { "data-id": 5 });
  type(env, "amount", "۵۰۰");
  await submit(env, "staff-purse");
  assert.equal(posts(calls).length, 0, "nothing is sent without a reason");
  type(env, "reason", "هدیه");
  await submit(env, "staff-purse");
  assert.equal(env.mini.app.state.sheet.kind, "staff-purse", "the window stays for another try");
  lost = false;
  await submit(env, "staff-purse");
  const [first, second] = posts(calls).map(([, , body]) => body);
  assert.deepEqual({ ...first }, { amount: "500", mode: "credit", reason: "هدیه", key: second.key });
  assert.match(first.key, /^[0-9a-f]{32}$/);
  assert.equal(env.mini.app.state.sheet.kind, "staff-customer");
  await act("staff-wallet", { "data-id": 5 });
  type(env, "amount", "500");
  type(env, "reason", "هدیه");
  await submit(env, "staff-purse");
  assert.notEqual(posts(calls)[2][2].key, first.key);
});

test("a service or a representative with no other plan is told so", async () => {
  const { env } = await boot();
  assert.ok(env.mini.people.planListHtml({ plans: [] }, 9).includes("<p>پلن دیگری برای این سرویس نیست.</p>"));
  const nothing = { text: "در دسته پلنی نیست", hint: HOSTILE, fix: "setting", label: "تنظیم", path: "/settings?tab=x&y=1#z" };
  const why = env.mini.people.planListHtml({ plans: [], nothing }, 9, true);
  assert.ok(why.includes("<p>در دسته پلنی نیست</p>") && !why.includes(HOSTILE));
  assert.ok(why.includes('data-action="open-panel" data-path="/settings?tab=x&amp;y=1#z"'));
  // No button without a panel address, or for staff who may not open the page.
  assert.ok(!env.mini.people.planListHtml({ plans: [], nothing }, 9, false).includes("<button"));
  assert.ok(!env.mini.people.planListHtml({ plans: [], nothing: { ...nothing, path: "" } }, 9, true).includes("<button"));
  assert.ok(env.mini.render.resellerPlansHtml([]).includes("<p>پلن دیگری برای تغییر نیست.</p>"));
});

test("a plan change shows the prices of the server, asks for the reason and sends the chosen payment", async () => {
  const ways = [{ way: "difference", title: "ارتقا", text: HOSTILE, amount: 300, payments: ["invoice", "wallet", "free"], lines: [], warnings: [] }];
  const plans = { wallet: 900, plans: [{ id: 2, name: HOSTILE, days: 30, gigabytes: 50, from_amount: 300, ways }] };
  const { env, calls, act } = await boot({ overrides: [
    [/GET .*\/services\/9\/plans/, () => ({ status: 200, body: plans })],
    [/POST .*\/services\/9\/plan$/, () => ({ status: 200, body: { changed: true, message: "شد" } })],
  ] });
  const html = () => env.element("sheet-body").innerHTML;
  await act("staff-service", { "data-id": 9 });
  assert.ok(html().includes('data-action="staff-moves"'));
  await act("staff-moves", { "data-id": 9 });
  assert.ok(isSafe(html()) && html().includes('data-action="staff-move-pick"'));
  await act("staff-move-pick", { "data-id": 9, "data-plan": 2 });
  assert.ok(isSafe(html()) && html().includes('data-action="staff-move-way"'));
  await act("staff-move-way", { "data-id": 9, "data-plan": 2, "data-way": "difference" });
  assert.ok(isSafe(html()) && html().includes("ارسال صورت‌حساب"));
  env.mini.app.ACTIONS["staff-mode"](trigger({ "data-tab": "wallet", "data-mode": "wallet" }));
  await submit(env, "staff-move");
  assert.equal(posts(calls).length, 0, "nothing is sent without a reason");
  type(env, "reason", "درخواست");
  await submit(env, "staff-move");
  const { key, ...body } = posts(calls)[0][2];
  assert.match(key, /^[0-9a-f]{32}$/);
  assert.deepEqual(body, { plan_id: 2, way: "difference", payment: "wallet", amount: 300, reason: "درخواست" });
  assert.equal(env.mini.app.state.sheet.kind, "staff-service");
});

test("when the panel never answered the server, its words are shown and the service is read again before a repeat", async () => {
  const text = "پاسخ پنل نرسید و معلوم نیست انجام شده باشد";
  const { env, calls, act } = await boot({ overrides: [[/POST .*\/renew/, () => ({ status: 502, body: { detail: text }, headers: { "X-Mini-Error": "unknown_outcome" } })]] });
  await act("staff-service", { "data-id": 9 });
  for (let i = 0; i < 2; i += 1) {
    await act("staff-renew", { "data-id": 9 });
    type(env, "reason", "جبران");
    await submit(env, "staff-renew");
    assert.equal(env.mini.app.state.sheet.kind, "staff-service");
  }
  assert.ok(env.toasts.some((toast) => toast.textContent.includes(text)));
  assert.equal(calls.filter(([method, url]) => method === "GET" && url.endsWith("/services/9")).length, 3);
  const [first, second] = posts(calls).map(([, , body]) => body.key);
  assert.notEqual(first, second, "a deliberate repeat is a new request");
});

test("a decrease larger than the balance is not sent, and switching the kind keeps what was typed", async () => {
  const { env, calls, act } = await boot();
  await act("staff-customer", { "data-id": 5 });
  await act("staff-wallet", { "data-id": 5 });
  type(env, "amount", "1500");
  type(env, "reason", "اشتباه");
  await act("staff-mode", { "data-tab": "debit" });
  const html = env.element("sheet-body").innerHTML;
  assert.ok(html.includes('value="1500"') && html.includes('value="اشتباه"') && html.includes("کافی نیست"));
  await submit(env, "staff-purse");
  assert.equal(posts(calls).length, 0);
});

test("two quick taps send one request", async () => {
  let answer;
  const { env, calls, act } = await boot({ overrides: [[/POST .*\/block/, () => new Promise((resolve) => { answer = resolve; })]] });
  await act("staff-customer", { "data-id": 5 });
  await act("staff-block", { "data-id": 5 });
  type(env, "reason", "آزار");
  await submit(env, "staff-reason");
  await submit(env, "staff-reason");
  assert.equal(posts(calls).length, 1);
  assert.deepEqual({ ...posts(calls)[0][2] }, { on: true, reason: "آزار" });
  env.mini.app.closeSheet();
  answer({ status: 200, body: { ok: true, changed: true } });
  await settle();
  assert.equal(env.mini.app.state.sheet, null, "an answer that lands late opens no window over the page");
});

test("an unfinished void goes on with the choices it was started with, and only after a yes", async () => {
  const open = { ...payment, open_void: { reason: "رسید تکراری", refund: true } };
  const lists = [[/GET .*\/payments/, () => ({ status: 200, body: { items: [open], has_more: false } })]];
  let t = await boot({ overrides: lists, confirm: false });
  await t.act("finance-tab", { "data-tab": "payments" });
  await t.act("staff-payment", { "data-id": 20 });
  assert.ok(t.env.element("sheet-body").innerHTML.includes("ادامهٔ ابطال"));
  await t.act("staff-void-resume", { "data-id": 20 });
  assert.equal(posts(t.calls).length, 0);
  t = await boot({ overrides: lists });
  await t.act("finance-tab", { "data-tab": "payments" });
  await t.act("staff-payment", { "data-id": 20 });
  await t.act("staff-void-resume", { "data-id": 20 });
  assert.deepEqual({ ...posts(t.calls)[0][2] }, { reason: "رسید تکراری", refund: true, fake: false });
});

test("searching and filtering ask the server for that list only", async () => {
  const { env, calls, act } = await boot();
  env.mini.app.go("customers");
  await settle();
  env.dispatch("input", { ...trigger({ "data-input": "staff-search", "data-list": "customers" }), value: " علی " });
  await settle();
  await act("staff-filter");
  await act("staff-filter-pick", { "data-id": "blocked" });
  assert.deepEqual(calls.filter(([, url]) => url.includes("/staff/customers")).map(([, url]) => decodeURIComponent(url.split("customers")[1])),
    ["", "?q=علی", "?q=علی&only=blocked"]);
});

test("a person without a right sees neither its part nor its button", async () => {
  const { env, act } = await boot({ rights: { customers: false, orders: true, payments: false, report: false } });
  env.mini.app.go("customers");
  await settle();
  let html = env.element("root").innerHTML;
  assert.ok(!html.includes("staff-customer-new") && !html.includes('data-list="customers"'));
  await act("finance-tab", { "data-tab": "orders" });
  html = env.element("root").innerHTML;
  assert.ok(!html.includes('data-tab="payments"') && !html.includes('data-tab="report"'));
  await act("staff-order", { "data-id": 30 });
  assert.ok(!env.element("sheet-body").innerHTML.includes("staff-customer"), "the customer's card is not offered");
});

(async () => {
  let failed = 0;
  for (const [name, fn] of tests) {
    try { await fn(); } catch (err) { failed += 1; console.error("FAIL", name); console.error(err); }
  }
  if (failed) process.exit(1);
  console.log(`miniapp staff people: ${tests.length} passed`);
})();
