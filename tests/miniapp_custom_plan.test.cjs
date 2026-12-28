"use strict";
// Mini App custom plan: offers, size steppers and typing, server quotes, one checkout per tap, pay and release.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle } = require("./miniapp_env.cjs");

const HOSTILE = "<img src=x onerror=alert(1)>";
const ME = {
  persona: "user", commerce_allowed: true, currency: "تومان", panel_base: "",
  nav: [{ id: "home", label: "خانه", icon: "home" }, { id: "services", label: "سرویس‌ها", icon: "svc" }, { id: "shop", label: "خرید", icon: "shop" }, { id: "account", label: "حساب", icon: "account" }],
  user: { id: 1, name: "a" },
  customer: { wallet: 100000, wallet_pay_enabled: true, qr_enabled: true, commerce_allowed: true, home: { service_count: 0, attention: [], recent: [] } },
};
const SHOP_OFFER = { category_id: null, name: "پلن دلخواه", min_gb: 1, max_gb: 3, min_days: 1, max_days: 60 };
const CATEGORY_OFFER = { category_id: 9, name: "پلن دلخواه — " + HOSTILE, min_gb: 5, max_gb: 20, min_days: 30, max_days: 60 };
const PLANS = {
  wallet_pay_enabled: true,
  plans: [{ id: 1, name: "a", price: 100000, days: 30, gb: 50, is_trial: false }],
  custom_plans: [SHOP_OFFER, CATEGORY_OFFER],
};

function price(url) {
  const q = new URL(url, "http://x").searchParams;
  return Number(q.get("gb")) * 1000 + Number(q.get("days")) * 500;
}

function router(overrides) {
  return async (method, url, body) => {
    for (const [pattern, handler] of overrides || []) {
      if (pattern.test(method + " " + url)) return handler(body, url);
    }
    if (url === "/api/mini/me") return { status: 200, body: ME };
    if (url === "/api/mini/plans") return { status: 200, body: PLANS };
    if (url.startsWith("/api/mini/custom-plan/quote")) return { status: 200, body: { price: price(url), original_price: null } };
    if (url === "/api/mini/custom-plan/checkout") {
      return { status: 200, body: { checkout: { order_id: 77, amount: body.price, original_amount: body.price, discount: 0, code: "", ...body } } };
    }
    if (/\/cancel$/.test(url)) return { status: 200, body: { ok: true } };
    if (/\/77\/pay$/.test(url)) return { status: 200, body: { ok: true, message: "ok" } };
    if (url.startsWith("/api/mini/")) return { status: 200, body: { items: [], recent: [] } };
    return { status: 404, body: { detail: "پیدا نشد" } };
  };
}

/** Open the shop with the custom offer ``key`` picked. */
async function openCustom(key, overrides) {
  const env = loadMiniApp({ routes: router(overrides) });
  env.mini.app.start();
  await settle();
  env.mini.app.go("shop");
  await settle();
  env.mini.app.state.selectedPlanId = key;
  env.mini.app.go("shop");
  await settle();
  return env;
}

function sizeInput(field, value) {
  return {
    value, form: null,
    matches: (selector) => selector === "[data-input=custom-size]",
    getAttribute: (name) => ({ "data-field": field }[name] ?? null),
  };
}

function customForm(code) {
  const button = { disabled: false, isConnected: true };
  return {
    elements: { code: { value: code || "" } },
    getAttribute: (n) => ({ "data-form": "custom-plan" }[n] ?? null),
    querySelector: () => button,
  };
}

const quotes = (env) => env.calls.filter((c) => c.url.startsWith("/api/mini/custom-plan/quote"));
const posts = (env, re) => env.calls.filter((c) => c.method === "POST" && re.test(c.url));
const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("every offer is listed after the plans with its name escaped", async () => {
  const env = await openCustom("custom");
  const html = env.element("root").innerHTML;
  assert.ok(html.includes('data-id="custom"') && html.includes('data-id="custom-9"'));
  assert.ok(!html.includes(HOSTILE), "the category name is escaped");
});

test("picking an offer quotes its smallest size from the server and enables «ادامه خرید»", async () => {
  const env = await openCustom("custom");
  assert.equal(quotes(env).length, 1);
  assert.equal(quotes(env)[0].url, "/api/mini/custom-plan/quote?gb=1&days=1");
  assert.ok(env.element("custom-quote").innerHTML.includes("۱٬۵۰۰"));
  assert.equal(env.element("custom-submit").disabled, false);
});

test("steppers stay inside the range and each change is quoted again", async () => {
  const env = await openCustom("custom");
  const plus = trigger({ "data-field": "gb", "data-step": 1 });
  for (let i = 0; i < 5; i += 1) env.mini.app.ACTIONS["custom-step"](plus);
  await settle();
  assert.equal(env.mini.app.state.custom.gb, 3, "never above max_gb");
  assert.equal(quotes(env).at(-1).url, "/api/mini/custom-plan/quote?gb=3&days=1");
  env.mini.app.ACTIONS["custom-step"](trigger({ "data-field": "days", "data-step": -1 }));
  assert.equal(env.mini.app.state.custom.days, 1, "never below min_days");
});

test("a typed size outside the range is not quoted and blocks the purchase", async () => {
  const env = await openCustom("custom");
  const before = quotes(env).length;
  env.dispatch("input", sizeInput("gb", "۹۹"));
  await settle();
  assert.equal(quotes(env).length, before);
  assert.ok(env.element("custom-low").innerHTML.includes("حجم باید بین"));
  assert.equal(env.element("custom-submit").disabled, true);
  await env.mini.app.submitForm(customForm());
  assert.equal(posts(env, /custom-plan\/checkout/).length, 0);
  env.dispatch("input", sizeInput("gb", "۲"));
  await settle();
  assert.equal(quotes(env).at(-1).url, "/api/mini/custom-plan/quote?gb=2&days=1", "Persian digits are read");
});

test("«ادامه خرید» sends the quoted price once, then the order is paid from its card", async () => {
  const env = await openCustom("custom");
  const f = customForm(" OFF20 ");
  await Promise.all([env.mini.app.submitForm(f), env.mini.app.submitForm(f)]);
  await settle();
  const sent = posts(env, /custom-plan\/checkout$/);
  assert.equal(sent.length, 1, "a double tap makes one order");
  assert.deepEqual(sent[0].body, { category_id: null, gb: 1, days: 1, price: 1500, code: "OFF20" });
  assert.equal(env.mini.app.state.checkout.order_id, 77);
  assert.ok(env.element("checkout").innerHTML.includes('data-action="checkout-pay"') && env.element("checkout").innerHTML.includes("موجودی کیف پول"));
  await env.mini.app.ACTIONS["checkout-pay"](trigger({}));
  await settle();
  assert.equal(posts(env, /\/77\/pay$/).length, 1);
  assert.equal(env.mini.app.state.checkout, null);
  assert.equal(env.mini.app.state.custom, null);
});

test("a category offer quotes and orders with its category", async () => {
  const env = await openCustom("custom-9");
  assert.equal(quotes(env)[0].url, "/api/mini/custom-plan/quote?gb=5&days=30&category_id=9");
  await env.mini.app.submitForm(customForm());
  await settle();
  assert.equal(posts(env, /custom-plan\/checkout$/)[0].body.category_id, 9);
});

test("a price above the wallet disables the purchase and offers a top-up", async () => {
  const env = await openCustom("custom", [[/custom-plan\/quote/, () => ({ status: 200, body: { price: 500000, original_price: null } })]]);
  assert.equal(env.element("custom-submit").disabled, true);
  assert.ok(env.element("custom-low").innerHTML.includes("موجودی کیف پول کافی نیست"));
  await env.mini.app.submitForm(customForm());
  assert.equal(posts(env, /custom-plan\/checkout/).length, 0);
});

test("a refused checkout shows the reason and asks for a fresh quote", async () => {
  const env = await openCustom("custom", [[/POST \/api\/mini\/custom-plan\/checkout/, () => ({ status: 400, body: { detail: "قیمت تغییر کرده است" } })]]);
  const before = quotes(env).length;
  await env.mini.app.submitForm(customForm());
  await settle();
  assert.equal(env.mini.app.state.checkout, null);
  assert.equal(quotes(env).length, before + 1);
});

test("cancelling the custom order or leaving the shop releases it", async () => {
  let env = await openCustom("custom");
  await env.mini.app.submitForm(customForm());
  await settle();
  await env.mini.app.ACTIONS["checkout-cancel"](trigger({}));
  await settle();
  assert.equal(posts(env, /\/77\/cancel$/).length, 1);
  assert.ok(env.element("checkout").innerHTML.includes("custom-submit"), "back to the size form");

  env = await openCustom("custom");
  await env.mini.app.submitForm(customForm());
  await settle();
  env.mini.app.go("account");
  await settle();
  assert.equal(posts(env, /\/77\/cancel$/).length, 1);
});

(async () => {
  for (const [name, fn] of tests) {
    try {
      await fn();
      console.log("ok -", name);
    } catch (err) {
      console.error("not ok -", name);
      console.error(err);
      process.exitCode = 1;
    }
  }
})();
