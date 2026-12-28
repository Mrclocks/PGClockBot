"use strict";
// Mini App wheel result: a won volume or days gift is put on a chosen service, and a won plan is claimed, from the popup.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle } = require("./miniapp_env.cjs");

const HOSTILE = "<img src=x onerror=alert(1)>";

function me() {
  return {
    persona: "user", commerce_allowed: true, currency: "تومان", panel_base: "", brand: null,
    nav: [{ id: "home", label: "خانه", icon: "home" }, { id: "account", label: "حساب", icon: "account" }],
    user: { id: 1, name: "a" },
    customer: { wallet: 0, wallet_pay_enabled: true, qr_enabled: true, commerce_allowed: true,
      home: { service_count: 0, attention: [], recent: [] }, wheel: { enabled: true, free_spins: 0 } },
  };
}

const WHEEL = { enabled: true, can_spin: true, block_reason: "", spin_cost: 10, free_spins_left: 0, points: 300,
  spins_today: 1, daily_limit: 3 };

function result(over) {
  return { prize_id: 7, prize_label: "۵ گیگ", prize_type: "traffic_gb", type_label: "ترافیک (گیگ)", prize_value: 5,
    won: true, used_free_spin: false, cost_points: 10, discount_code: "", replayed: false, gift: true, gift_id: 41,
    ...(over || {}) };
}

/** ``gifts`` answers the gift requests: (method, url, body) -> {status, body}, or throws for a lost answer. */
async function boot(spinResult, gifts) {
  const calls = [];
  const env = loadMiniApp({ routes: async (method, url, body) => {
    calls.push([method, url, body]);
    if (url === "/api/mini/me") return { status: 200, body: me() };
    if (url === "/api/mini/club/wheel") return { status: 200, body: { wheel: WHEEL, prizes: ["۵ گیگ", "پوچ"] } };
    if (method === "POST" && url === "/api/mini/club/wheel/spin") return { status: 200, body: { result: spinResult, wheel: WHEEL } };
    if (url.startsWith("/api/mini/gifts/")) return gifts(method, url, body);
    if (url === "/api/mini/club") return { status: 200, body: { club: { enabled: true, points: 0, referral: {}, rewards: [], services: [], discounts: [], history: [] } } };
    if (url.startsWith("/api/mini/activity")) return { status: 200, body: { items: [] } };
    if (url === "/api/mini/gifts") return { status: 200, body: { gifts: [] } };
    return { status: 404, body: { detail: "پیدا نشد" } };
  } });
  env.mini.app.start();
  await settle();
  env.mini.app.go("wheel");
  await settle();
  env.mini.app.ACTIONS["wheel-spin"](trigger({}));
  await settle();
  return { env, calls };
}

function servicesRoute(services, applyAnswer) {
  return (method, url, body) => {
    if (method === "GET" && url === "/api/mini/gifts/41/services") return { status: 200, body: { gift: { id: 41, label: "۵ گیگ" }, services } };
    if (method === "POST" && url === "/api/mini/gifts/41/apply") return applyAnswer(body);
    return { status: 404, body: { detail: "پیدا نشد" } };
  };
}

const TWO = [{ id: 3, name: "alpha" }, { id: 9, name: HOSTILE }];
const body = (env) => env.element("sheet-body").innerHTML;
const posts = (calls, tail) => calls.filter(([m, u]) => m === "POST" && u.endsWith(tail));

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("a volume gift lists the customer's services escaped, and «اعمال» waits for a pick", async () => {
  const { env } = await boot(result(), servicesRoute(TWO, () => ({ status: 500, body: {} })));
  const html = body(env);
  assert.ok(html.includes('data-action="wheel-gift-pick" data-service="3"') && html.includes('data-service="9"'));
  assert.ok(html.includes("&lt;img") && !html.includes("<img src=x"));
  assert.ok(/data-action="wheel-gift-apply" disabled/.test(html), "nothing is applied before a service is picked");
  assert.ok(html.includes(">بعداً<"), "closing keeps the gift for later");
});

test("picking a service and pressing «اعمال» sends that service once and shows the success in green", async () => {
  const { env, calls } = await boot(result(), servicesRoute(TWO, () => ({ status: 200, body: { review: false, message: "۵ گیگ به سرویس اضافه شد" } })));
  env.mini.app.ACTIONS["wheel-gift-pick"](trigger({ "data-service": "9" }));
  assert.ok(/aria-checked="true" data-action="wheel-gift-pick" data-service="9"/.test(body(env)));
  assert.equal(body(env).match(/aria-checked="true"/g).length, 1);
  assert.ok(env.element("sheet").classList.contains("is-still"), "the prize does not celebrate again for a pick");
  env.mini.app.ACTIONS["wheel-gift-apply"](trigger({}));
  env.mini.app.ACTIONS["wheel-gift-apply"](trigger({}));
  await settle();
  const applied = posts(calls, "/apply");
  assert.equal(applied.length, 1, "a double tap applies once");
  assert.deepEqual(applied[0][2], { service_id: 9 });
  assert.ok(body(env).includes("notice is-ok") && body(env).includes("به سرویس اضافه شد"));
  assert.ok(!body(env).includes("wheel-gift-apply"), "a settled gift offers no second apply");
});

test("a service the server did not list cannot be picked", async () => {
  const { env, calls } = await boot(result(), servicesRoute(TWO, () => ({ status: 200, body: { review: false, message: "ok" } })));
  env.mini.app.ACTIONS["wheel-gift-pick"](trigger({ "data-service": "77" }));
  env.mini.app.ACTIONS["wheel-gift-apply"](trigger({}));
  await settle();
  assert.equal(posts(calls, "/apply").length, 0);
});

test("one usable service starts picked; a refusal keeps the picker for another try", async () => {
  const { env, calls } = await boot(result(), servicesRoute([{ id: 3, name: "alpha" }], () => ({ status: 400, body: { detail: "این سرویس هدیه را نمی‌پذیرد" } })));
  assert.ok(!/data-action="wheel-gift-apply" disabled/.test(body(env)));
  env.mini.app.ACTIONS["wheel-gift-apply"](trigger({}));
  await settle();
  assert.equal(posts(calls, "/apply").length, 1);
  assert.ok(body(env).includes("notice is-danger") && body(env).includes("نمی‌پذیرد"));
  assert.ok(body(env).includes('data-action="wheel-gift-apply"'));
});

test("a lost answer is never sent again and points to «هدیه‌های من»", async () => {
  const { env, calls } = await boot(result(), servicesRoute([{ id: 3, name: "alpha" }], () => { throw new Error("offline"); }));
  env.mini.app.ACTIONS["wheel-gift-apply"](trigger({}));
  await settle();
  assert.equal(posts(calls, "/apply").length, 1);
  assert.ok(body(env).includes("نتیجه مشخص نشد") && !body(env).includes('data-action="wheel-gift-apply"'));
});

test("a gift held for review says so in amber", async () => {
  const { env } = await boot(result(), servicesRoute([{ id: 3, name: "alpha" }], () => ({ status: 200, body: { review: true, message: "برای بررسی ثبت شد" } })));
  env.mini.app.ACTIONS["wheel-gift-apply"](trigger({}));
  await settle();
  assert.ok(body(env).includes("notice is-warn") && body(env).includes("برای بررسی ثبت شد"));
});

test("no usable service keeps the gift for later without an apply button", async () => {
  const { env } = await boot(result({ prize_type: "time_days", prize_label: "۷ روز" }), servicesRoute([], () => ({ status: 500, body: {} })));
  assert.ok(body(env).includes("سرویسی ندارید") && body(env).includes("هدیه‌های من"));
  assert.ok(!body(env).includes("wheel-gift-apply") && body(env).includes(">عالی<"));
});

test("a plan prize is claimed as a new service with one tap", async () => {
  const { env, calls } = await boot(result({ prize_type: "service_plan", prize_label: "سرویس ۱ ماهه", prize_value: 4 }), (method, url) => {
    if (method === "POST" && url === "/api/mini/gifts/41/claim") return { status: 200, body: { review: false, service_id: 12, message: "سرویس هدیه ساخته شد" } };
    return { status: 404, body: { detail: "پیدا نشد" } };
  });
  assert.equal(calls.filter(([, u]) => u.endsWith("/services")).length, 0, "a plan gift needs no service list");
  assert.ok(body(env).includes('data-action="wheel-gift-claim"'));
  env.mini.app.ACTIONS["wheel-gift-claim"](trigger({}));
  await settle();
  assert.equal(posts(calls, "/claim").length, 1);
  assert.ok(body(env).includes("سرویس هدیه ساخته شد") && !body(env).includes("wheel-gift-claim"));
});

test("an answer that comes after the popup closed does not draw into the next sheet", async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const { env } = await boot(result(), async (method, url) => {
    if (url === "/api/mini/gifts/41/services") {
      await gate;
      return { status: 200, body: { gift: { id: 41 }, services: TWO } };
    }
    return { status: 404, body: { detail: "پیدا نشد" } };
  });
  env.mini.app.closeSheet();
  release();
  await settle();
  assert.ok(!body(env).includes("wheel-gift-pick"));
});

(async () => {
  for (const [name, fn] of tests) {
    try {
      await fn();
    } catch (err) {
      console.error(`FAIL ${name}`);
      throw err;
    }
  }
  console.log(`Mini App wheel gift apply: ${tests.length} checks passed`);
})().catch((err) => { console.error(err); process.exit(1); });
