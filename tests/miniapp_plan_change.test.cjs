"use strict";
// Mini App plan change: the server's plans and ways, bought with the amount and key that were shown.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle } = require("./miniapp_env.cjs");

const ME = {
  persona: "user", commerce_allowed: true, currency: "تومان", panel_base: "",
  nav: [{ id: "home" }, { id: "services" }, { id: "shop" }, { id: "account" }], user: { id: 1, name: "n", role: "user" },
  customer: { wallet: 900000, wallet_pay_enabled: true, qr_enabled: true, commerce_allowed: true,
    home: { service_count: 1, attention: [], recent: [] } },
};
const HOSTILE = "<img src=x onerror=alert(1)>";
const OFFERS = [
  { way: "difference", title: "تا پایان همین دوره", explanation: HOSTILE, amount: 300, lines: ["حجم مانده بعد از تغییر: 47 GB"], warnings: [HOSTILE], request_key: "a".repeat(32) },
  { way: "fresh", title: "شروع دورهٔ تازه از امروز", explanation: "", amount: 371, lines: [], warnings: [], request_key: "b".repeat(32) },
];
const CHANGE = { wallet_pay_enabled: true, current: "x", plans: [{ id: 2, name: HOSTILE, gb: 50, days: 30, price: 500, from_amount: 300, note: HOSTILE, offers: OFFERS }] };
const RENEWAL = { wallet_pay_enabled: true, grouped: false, plan_change: true, plans: [{ id: 1, name: "ماهانه", price: 200, days: 30, gb: 10 }] };

async function boot({ renewal = RENEWAL, change = CHANGE, buy } = {}) {
  const posts = [];
  const routes = async (method, url, init) => {
    if (url === "/api/mini/me") return { status: 200, body: ME };
    if (url === "/api/mini/service/7/renewal-options") return { status: 200, body: renewal };
    if (url === "/api/mini/service/7/plan-change") return { status: 200, body: change };
    if (url === "/api/mini/plan-change") {
      posts.push(typeof init === "string" ? JSON.parse(init) : (init && init.body ? JSON.parse(init.body) : init));
      return buy || { status: 200, body: { ok: true, message: "شد" } };
    }
    return { status: 404, body: { detail: "not found" } };
  };
  const env = loadMiniApp({ routes });
  env.mini.app.start();
  await settle();
  const act = async (name, attrs) => { await env.mini.app.ACTIONS[name](trigger({ "data-id": 7, ...attrs })); await settle(); };
  return { env, posts, act, sheet: () => env.element("sheet-body").innerHTML };
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("the entry shows only when the server says the service may change", async () => {
  const open = await boot();
  await open.act("renew");
  assert.ok(open.sheet().includes('data-action="plan-change"'));
  const closed = await boot({ renewal: { ...RENEWAL, plan_change: false } });
  await closed.act("renew");
  assert.ok(!closed.sheet().includes('data-action="plan-change"'));
});

test("the plans and their ways are shown escaped, each way with its own pay button", async () => {
  const { act, sheet } = await boot();
  await act("plan-change");
  assert.ok(sheet().includes('data-action="plan-change-pick" data-id="7" data-plan="2"'));
  assert.ok(!sheet().includes("<img src=x"));
  await act("plan-change-pick", { "data-plan": 2 });
  assert.ok(sheet().includes('data-way="difference"') && sheet().includes('data-way="fresh"'));
  assert.ok(!sheet().includes("<img src=x"));
});

test("the shown amount and key are sent, and a way that was not offered buys nothing", async () => {
  const { act, posts } = await boot();
  await act("plan-change");
  await act("confirm-plan-change", { "data-plan": 2, "data-way": "auto" });
  await act("confirm-plan-change", { "data-plan": 9, "data-way": "fresh" });
  assert.equal(posts.length, 0);
  await act("confirm-plan-change", { "data-plan": 2, "data-way": "fresh" });
  assert.deepEqual(posts, [{ service_id: 7, plan_id: 2, way: "fresh", amount: 371, request_key: "b".repeat(32) }]);
});

test("a window with nothing to choose says why", async () => {
  const none = await boot({ change: { ...CHANGE, plans: [], nothing: "پلن گران‌تری نیست." } });
  await none.act("plan-change");
  assert.ok(none.sheet().includes("<p>پلن گران‌تری نیست.</p>"));
  const off = await boot({ change: { ...CHANGE, wallet_pay_enabled: false } });
  await off.act("plan-change");
  assert.ok(off.sheet().includes("<p>پرداخت با کیف پول غیرفعال است.</p>"));
});

test("a repeat after a refusal keeps the same key", async () => {
  const { act, posts } = await boot({ buy: { status: 500, body: { detail: "x" } } });
  await act("plan-change");
  await act("confirm-plan-change", { "data-plan": 2, "data-way": "difference" });
  await act("confirm-plan-change", { "data-plan": 2, "data-way": "difference" });
  assert.equal(posts.length, 2);
  assert.equal(posts[0].request_key, posts[1].request_key);
});

(async () => {
  for (const [name, fn] of tests) {
    try { await fn(); } catch (err) { console.error(`FAILED: ${name}`); throw err; }
  }
  console.log(`miniapp_plan_change: ${tests.length} passed`);
})().catch((err) => { console.error(err); process.exit(1); });
