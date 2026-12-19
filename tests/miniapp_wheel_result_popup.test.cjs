"use strict";
// Mini App wheel result: a centred popup, green for a prize and red for none, with the one next step that fits.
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

function wheelRow(over) {
  return { enabled: true, can_spin: true, block_reason: "", spin_cost: 10, free_spins_left: 0, points: 300,
    spins_today: 1, daily_limit: 3, ...(over || {}) };
}

function result(over) {
  return { prize_id: 7, prize_label: "۵ گیگ", prize_type: "traffic_gb", type_label: "ترافیک (گیگ)", prize_value: 5,
    won: true, used_free_spin: false, cost_points: 10, discount_code: "", replayed: false, gift: false, ...(over || {}) };
}

async function boot(spins) {
  const calls = [];
  let n = 0;
  const env = loadMiniApp({ routes: async (method, url) => {
    calls.push([method, url]);
    if (url === "/api/mini/me") return { status: 200, body: me() };
    if (url === "/api/mini/club/wheel") return { status: 200, body: { wheel: wheelRow(), prizes: ["۵ گیگ", "پوچ"] } };
    if (method === "POST" && url === "/api/mini/club/wheel/spin") {
      const [res, wheel] = spins[Math.min(n, spins.length - 1)];
      n += 1;
      return { status: 200, body: { result: res, wheel } };
    }
    if (url === "/api/mini/club") return { status: 200, body: { club: { enabled: true, points: 0, referral: {}, rewards: [], services: [], discounts: [], history: [] } } };
    if (url.startsWith("/api/mini/activity")) return { status: 200, body: { items: [] } };
    return { status: 404, body: { detail: "پیدا نشد" } };
  } });
  env.mini.app.start();
  await settle();
  env.mini.app.go("wheel");
  await settle();
  return { env, calls };
}

async function spin(env) {
  env.mini.app.ACTIONS["wheel-spin"](trigger({}));
  await settle();
}

const spinCalls = (calls) => calls.filter(([m, u]) => m === "POST" && u === "/api/mini/club/wheel/spin").length;

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("a prize opens a green popup with the escaped prize and its cost", async () => {
  const { env } = await boot([[result({ prize_label: HOSTILE }), wheelRow()]]);
  await spin(env);
  const sheet = env.element("sheet");
  const body = env.element("sheet-body").innerHTML;
  assert.equal(sheet.hidden, false);
  assert.ok(sheet.classList.contains("is-pop"));
  assert.equal(sheet.dataset.pop, "won");
  assert.ok(body.includes("&lt;img") && !body.includes("<img src=x"));
  assert.ok(body.includes("هزینه: ۱۰ امتیاز"));
  assert.equal(body.split('class="result-spark"').length - 1, 8, "a prize throws sparks");
});

test("no prize opens a red popup without sparks", async () => {
  const { env } = await boot([[result({ won: false, prize_type: "none", prize_label: "پوچ", used_free_spin: true }), wheelRow()]]);
  await spin(env);
  const body = env.element("sheet-body").innerHTML;
  assert.equal(env.element("sheet").dataset.pop, "lost");
  assert.ok(body.includes("این بار جایزه‌ای نبود") && body.includes("هزینه: چرخش رایگان"));
  assert.ok(!body.includes("result-spark"));
  assert.ok(!body.includes('data-action="wheel-spin-again"'));
});

test("closing the popup leaves a plain sheet for whatever opens next", async () => {
  const { env } = await boot([[result(), wheelRow()]]);
  await spin(env);
  env.mini.app.closeSheet();
  const sheet = env.element("sheet");
  assert.equal(sheet.hidden, true);
  assert.ok(!sheet.classList.contains("is-pop"));
  assert.equal(sheet.dataset.pop, undefined);
});

test("a won spin offers «دوباره بچرخان» only while the wheel can spin, and it spins once more", async () => {
  const bonus = result({ prize_label: "دوباره بچرخان", prize_type: "free_spin", type_label: "چرخش رایگان", prize_value: 1 });
  let { env, calls } = await boot([[bonus, wheelRow({ can_spin: true, free_spins_left: 1 })], [result(), wheelRow()]]);
  await spin(env);
  assert.ok(env.element("sheet-body").innerHTML.includes('data-action="wheel-spin-again"'));
  env.mini.app.ACTIONS["wheel-spin-again"](trigger({}));
  await settle();
  assert.equal(spinCalls(calls), 2);
  assert.equal(env.element("sheet").dataset.pop, "won");

  ({ env } = await boot([[bonus, wheelRow({ can_spin: false, block_reason: "استخر جوایز خالی است" })]]));
  await spin(env);
  assert.ok(!env.element("sheet-body").innerHTML.includes('data-action="wheel-spin-again"'));
});

test("a discount prize shows its code to copy and a gift prize points to «هدیه‌های من»", async () => {
  let { env } = await boot([[result({ prize_type: "discount_percent", discount_code: "WHEEL-AB12" }), wheelRow()]]);
  await spin(env);
  assert.ok(env.element("sheet-body").innerHTML.includes("WHEEL-AB12"));
  ({ env } = await boot([[result({ gift: true }), wheelRow()]]));
  await spin(env);
  assert.ok(env.element("sheet-body").innerHTML.includes("هدیه‌های من"));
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
  console.log(`Mini App wheel result popup: ${tests.length} checks passed`);
})().catch((err) => { console.error(err); process.exit(1); });
