"use strict";
// Mini App «اشتراک نمایندگی»: escaping, one purchase per tap, the generation sent, role gating.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle, STAFF_NAV, staffDesk } = require("./miniapp_env.cjs");

const HOSTILE = "<img src=x onerror=alert(1)>";

function me(persona) {
  return {
    persona, commerce_allowed: true, currency: "تومان", panel_base: "",
    nav: persona === "reseller" ? STAFF_NAV : [{ id: "home", label: "خانه", icon: "home" }, { id: "services", label: "سرویس‌ها", icon: "svc" },
      { id: "shop", label: "خرید", icon: "shop" }, { id: "account", label: "حساب", icon: "account" }],
    user: { id: 1, name: "n", role: persona },
    customer: { wallet: 900000, wallet_pay_enabled: true, qr_enabled: true, commerce_allowed: true,
      home: { service_count: 0, attention: [], recent: [] } },
  };
}

function subscription(extra) {
  return {
    wallet: 900000, plan_name: HOSTILE, is_payg: false, status: "active", expires_at: null, days_left: 12,
    base_gb: 100, extra_gb: 20, base_users: 10, extra_users: 0, generation: 4, usage: { users: 3, used_gb: 40 },
    renew_total: 500000, renew_days: 30, unavailable: null,
    packs: [{ id: 9, name: HOSTILE, description: "", gb: 200, users: 0, price: 250000 }],
    unit_gb: { unit_price: 1000, options: [1, 5, 10, 50] }, unit_users: null, ...(extra || {}),
  };
}

function boot(persona, subs, posts, usage) {
  const routes = async (method, url, body) => {
    if (url === "/api/mini/me") return { status: 200, body: me(persona) };
    if (url.startsWith("/api/mini/services")) return { status: 200, body: { items: [], next_before_id: null } };
    if (url === "/api/mini/reseller/subscription") return { status: 200, body: subs() };
    if (url === "/api/mini/reseller/usage" && usage) return { status: 200, body: usage };
    if (url === "/api/mini/ops") return { status: 200, body: { stats: {}, today: null, shop: { active: true }, ...staffDesk() } };
    if (method === "POST" && url.startsWith("/api/mini/reseller/")) {
      posts.push({ url, body });
      return { status: 200, body: { ok: true, message: "ok", wallet: 1 } };
    }
    return { status: 404, body: { detail: "not found" } };
  };
  const env = loadMiniApp({ routes });
  env.mini.app.start();
  return settle().then(() => env);
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("the subscription screen escapes pack and plan names", async () => {
  const env = await boot("reseller", () => subscription(), []);
  env.mini.app.go("subscription");
  await settle();
  const html = env.element("root").innerHTML;
  assert.ok(!html.includes("<img"), "hostile names are escaped");
  assert.ok(html.includes('data-action="res-pack-buy"') && html.includes("+۲۰۰ گیگ"));
  assert.ok(html.includes('data-action="res-renew"'));
});

test("a screen opened while the one before still loads its data is filled when the data lands", async () => {
  let land;
  const held = new Promise((resolve) => { land = resolve; });
  const env = loadMiniApp({ routes: async (method, url) => {
    if (url === "/api/mini/me") return { status: 200, body: me("reseller") };
    if (url === "/api/mini/ops") {
      await held;
      return { status: 200, body: { stats: { revenue: 0 }, shop: { active: true }, today: null, ...staffDesk() } };
    }
    return { status: 404, body: { detail: "not found" } };
  } });
  env.mini.app.start();
  await settle();
  env.mini.app.go("settings");
  await settle();
  assert.ok(env.element("root").innerHTML.includes("skeleton"));
  land();
  await settle();
  const html = env.element("root").innerHTML;
  assert.ok(!html.includes("skeleton"), "the loading picture is replaced");
  assert.ok(html.includes('data-path="/texts"'));
});

test("a pack purchase is sent once with the generation of the loaded screen", async () => {
  const posts = [];
  const env = await boot("reseller", () => subscription(), posts);
  env.mini.app.go("subscription");
  await settle();
  const tap = trigger({ "data-pack": 9 });
  await Promise.all([env.mini.app.ACTIONS["res-pack-buy"](tap), env.mini.app.ACTIONS["res-pack-buy"](tap)]);
  assert.equal(posts.length, 1, "the second tap is ignored while the first runs");
  assert.deepEqual(posts[0], { url: "/api/mini/reseller/pack", body: { pack_id: 9, generation: 4 } });
});

test("a pack that is not on the screen is never sent", async () => {
  const posts = [];
  const env = await boot("reseller", () => subscription(), posts);
  env.mini.app.go("subscription");
  await settle();
  await env.mini.app.ACTIONS["res-pack-buy"](trigger({ "data-pack": 77 }));
  await env.mini.app.ACTIONS["res-extra-buy"](trigger({ "data-kind": "gb", "data-amount": 7 }));
  await env.mini.app.ACTIONS["res-extra-buy"](trigger({ "data-kind": "users", "data-amount": 5 }));
  assert.equal(posts.length, 0);
});

const PLANS = [
  { id: 5, name: HOSTILE, gb: 200, users: 20, from_amount: 150000, ways: [{ way: "difference", title: "ارتقا", text: "ظرفیت بیشتر می‌شود", amount: 150000 }] },
  { id: 3, name: HOSTILE, gb: 50, users: 0, from_amount: 40000, ways: [{ way: "next_period", title: "دورهٔ بعد", text: "با پایان این دوره", amount: 40000 }] },
];

test("a plan is picked first, then its way; only what the screen offers is sent, with its price", async () => {
  const posts = [];
  const env = await boot("reseller", () => subscription({ plans: PLANS }), posts);
  const act = async (name, attrs) => { await env.mini.app.ACTIONS[name](trigger(attrs || {})); await settle(); };
  const sheet = () => env.element("sheet-body").innerHTML;
  env.mini.app.go("subscription");
  await settle();
  assert.ok(env.element("root").innerHTML.includes('data-action="res-plans"'));
  await act("res-plans");
  assert.ok(sheet().includes('data-action="res-plan-pick"') && !sheet().includes("<img"));
  await act("res-plan-pick", { "data-plan": 5 });
  assert.ok(sheet().includes('data-action="res-plan-confirm"') && sheet().includes("۱۵۰") && !sheet().includes("<img"));
  await act("res-plan-confirm", { "data-plan": 5, "data-way": "fresh" });
  await act("res-plan-confirm", { "data-plan": 6, "data-way": "difference" });
  assert.equal(posts.length, 0);
  await act("res-plan-confirm", { "data-plan": 5, "data-way": "difference" });
  assert.deepEqual(posts, [{ url: "/api/mini/reseller/upgrade", body: { plan_id: 5, way: "difference", amount: 150000, generation: 4 } }]);
});

test("a plan for the next period is chosen from the same list, and cancelled by its id", async () => {
  const posts = [];
  const waiting = { id: 8, name: HOSTILE, amount: 40000, error: "" };
  const env = await boot("reseller", () => subscription({ plans: PLANS, waiting }), posts);
  env.mini.app.go("subscription");
  await settle();
  const html = env.element("root").innerHTML;
  assert.ok(html.includes('data-action="res-next-cancel"') && !html.includes("<img"));
  await env.mini.app.ACTIONS["res-plan-confirm"](trigger({ "data-plan": 3, "data-way": "next_period" }));
  await settle();
  await env.mini.app.ACTIONS["res-next-cancel"](trigger({}));
  assert.deepEqual(posts, [
    { url: "/api/mini/reseller/next", body: { plan_id: 3, amount: 40000, generation: 4 } },
    { url: "/api/mini/reseller/next/cancel", body: { change_id: 8, generation: 4 } },
  ]);
});

test("a declined confirmation buys nothing", async () => {
  const posts = [];
  const routes = async (method, url, body) => {
    if (url === "/api/mini/me") return { status: 200, body: me("reseller") };
    if (url.startsWith("/api/mini/services")) return { status: 200, body: { items: [], next_before_id: null } };
    if (url === "/api/mini/reseller/subscription") return { status: 200, body: subscription() };
    if (method === "POST") posts.push({ url, body });
    return { status: 404, body: { detail: "not found" } };
  };
  const env = loadMiniApp({ routes, confirm: () => false });
  env.mini.app.start();
  await settle();
  env.mini.app.go("subscription");
  await settle();
  await env.mini.app.ACTIONS["res-renew"](trigger({}));
  assert.equal(posts.length, 0);
});

test("a plan without time shows why there is no renewal and offers no renew button", async () => {
  const note = "این پلن زمان ندارد";
  const env = await boot("reseller", () => subscription({ renew_total: null, renew_note: note }), []);
  env.mini.app.go("subscription");
  await settle();
  const html = env.element("root").innerHTML;
  assert.ok(html.includes(note) && !html.includes('data-action="res-renew"'));
});

test("the renew button says customers' usage is untouched", async () => {
  const env = await boot("reseller", () => subscription(), []);
  env.mini.app.go("subscription");
  await settle();
  assert.ok(env.element("root").innerHTML.includes("مصرف مشتریان شما دست‌نخورده"));
});

test("a customer cannot open the subscription screen", async () => {
  const env = await boot("user", () => subscription(), []);
  env.mini.app.go("subscription");
  await settle();
  assert.ok(!env.element("root").innerHTML.includes("res-pack-buy"));
  assert.ok(!env.calls.some((c) => c.url === "/api/mini/reseller/subscription"), "no request is made");
});

const USAGE = {
  balance: 180000, time_left: "حدود ۲۳ ساعت", bills_usage: true,
  totals: [{ label: "۲۴ ساعت اخیر", amount: 5000, traffic: "۵ گیگ" }],
  hours: [{ label: "۱۲:۰۰", amount: 5000, traffic: "۵ گیگ" }], top_users: [{ username: HOSTILE, used: "۳ گیگ" }],
};

test("a usage package opens its report, escaped; a fixed one has no such row", async () => {
  const env = await boot("reseller", () => subscription(), [], USAGE);
  env.mini.app.go("subscription");
  await settle();
  assert.ok(!env.element("root").innerHTML.includes("res-usage"));
  const payg = await boot("reseller", () => subscription({ is_payg: true }), [], USAGE);
  payg.mini.app.go("subscription");
  await settle();
  assert.ok(payg.element("root").innerHTML.includes('data-action="res-usage"'));
  await payg.mini.app.ACTIONS["res-usage"]();
  await settle();
  const html = payg.element("sheet-body").innerHTML;
  assert.ok(html.includes("ساعت به ساعت") && html.includes("حدود ۲۳ ساعت") && !html.includes("<img"));
  const down = payg.mini.render.usageReportHtml({ ...USAGE, top_users: null, hours: [] });
  assert.ok(down.includes("پاسارگارد جواب نداد") && down.includes("هزینه‌ای کم نشده"));
});

test("the usage cap is one tap or a typed number, sent once", async () => {
  const posts = [];
  const cap = { gb: 50, text: "۱ گیگ از ۵۰ گیگ", is_cut: false, choices: [50, 100] };
  const env = await boot("reseller", () => subscription({ is_payg: true }), posts, { ...USAGE, cap });
  const { ACTIONS } = env.mini.app;
  await ACTIONS["res-usage"]();
  assert.ok(env.element("sheet-body").innerHTML.includes('data-action="res-cap"'));
  ACTIONS["res-cap"]();
  assert.ok(env.element("sheet-body").innerHTML.includes("res-cap-off"));
  const { icon } = env.mini.rows;
  assert.ok(env.element("sheet-body").innerHTML.includes(`${icon("check", 18)}ذخیره`) && icon("check", 18) !== icon("home", 18));
  await ACTIONS["res-cap-set"](trigger({ "data-gb": "100" }));
  assert.deepEqual(JSON.parse(JSON.stringify(posts)), [{ url: "/api/mini/reseller/usage-cap", body: { gb: 100 } }]);
  assert.ok(!env.mini.render.usageReportHtml({ ...USAGE, cap }).includes("res-cap"), "the owner only reads it");
});

test("a reseller finds the package on the home screen, and leaves it back to home", async () => {
  const env = await boot("reseller", () => subscription(), []);
  assert.ok(env.element("root").innerHTML.includes('data-view="subscription"'), "on the capacity card");
  env.mini.app.go("subscription");
  await settle();
  assert.ok(env.element("root").innerHTML.includes("بازگشت به خانه"));
  env.mini.app.ACTIONS.back();
  assert.equal(env.mini.app.state.view, "home");
});

(async () => {
  for (const [name, fn] of tests) {
    try {
      await fn();
    } catch (err) {
      console.error("FAILED:", name);
      throw err;
    }
  }
  console.log(`Mini App reseller: ${tests.length} checks passed`);
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});

test("the renewal says what happens to the unused volume, escaped, on the screen and before the payment", async () => {
  const note = "۶۰ گیگ از بین می‌رود <b>";
  const env = await boot("reseller", () => subscription({ renew_note: note }), []);
  env.mini.app.go("subscription");
  await settle();
  const html = env.element("root").innerHTML;
  assert.ok(html.includes("مصرف مشتریان شما دست‌نخورده") && html.includes("۶۰ گیگ از بین می‌رود &lt;b&gt;"));
});
