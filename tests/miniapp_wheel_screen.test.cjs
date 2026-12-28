"use strict";
// Mini App wheel screen and its home shortcut: shown only while the wheel is open, with the waiting spins.
const assert = require("node:assert/strict");
const { loadMiniApp, settle } = require("./miniapp_env.cjs");

function me(over) {
  return {
    persona: "user", commerce_allowed: true, currency: "تومان", panel_base: "", brand: null,
    nav: [{ id: "home", label: "خانه", icon: "home" }, { id: "account", label: "حساب", icon: "account" }],
    user: { id: 1, name: "a" },
    customer: { wallet: 0, wallet_pay_enabled: true, qr_enabled: true, commerce_allowed: true,
      home: { service_count: 0, attention: [], recent: [] }, ...(over || {}) },
  };
}

function wheel(over) {
  return { wheel: { enabled: true, can_spin: true, block_reason: "", spin_cost: 10, free_spins_left: 2, points: 300,
    spins_today: 0, daily_limit: 3, ...(over || {}) }, prizes: ["۵ گیگ", "پوچ"] };
}

async function boot({ customer, wheelBody, sections } = {}) {
  const calls = [];
  const env = loadMiniApp({ routes: async (method, url) => {
    calls.push(url);
    if (url === "/api/mini/me") return { status: 200, body: { ...me(customer), ...(sections ? { sections } : {}) } };
    if (url === "/api/mini/club/wheel") return { status: 200, body: wheelBody || wheel() };
    if (url === "/api/mini/club") return { status: 200, body: { club: { enabled: true, points: 0, referral: {}, rewards: [], services: [], discounts: [], history: [] } } };
    if (url.startsWith("/api/mini/activity")) return { status: 200, body: { items: [] } };
    return { status: 404, body: { detail: "پیدا نشد" } };
  } });
  env.mini.app.start();
  await settle();
  return { env, calls };
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("an open wheel gets a home shortcut that counts the waiting spins", async () => {
  const { env } = await boot({ customer: { wheel: { enabled: true, free_spins: 2 } } });
  const html = env.element("root").innerHTML;
  const tile = html.split('data-view="wheel"')[1] || "";
  assert.ok(html.includes('data-view="wheel"'), "the wheel shortcut is on the home screen");
  assert.ok(tile.slice(0, 900).includes("گردونه"));
  assert.ok(tile.slice(0, 900).includes('class="count" aria-hidden="true">۲<'));
});

test("no waiting spins means no badge, and a closed wheel has no shortcut", async () => {
  let { env } = await boot({ customer: { wheel: { enabled: true, free_spins: 0 } } });
  const tile = env.element("root").innerHTML.split('data-view="wheel"')[1] || "";
  assert.ok(!tile.slice(0, 900).split("</button>")[0].includes('class="count"'));
  ({ env } = await boot({}));
  assert.ok(!env.element("root").innerHTML.includes('data-view="wheel"'));
});

test("a shop that has not opened its club shows neither the shortcut nor the screen", async () => {
  const { env, calls } = await boot({ customer: { wheel: { enabled: true, free_spins: 1 } }, sections: ["services", "shop"] });
  assert.ok(!env.element("root").innerHTML.includes('data-view="wheel"'));
  env.mini.app.go("wheel");
  await settle();
  assert.notEqual(env.mini.app.state.view, "wheel");
  assert.ok(!calls.includes("/api/mini/club/wheel"), "a closed section is never requested");
});

test("the wheel screen shows the wheel under one title with its spin button and back to the club", async () => {
  const { env } = await boot({ customer: { wheel: { enabled: true, free_spins: 2 } } });
  env.mini.app.go("club");
  env.mini.app.go("wheel");
  await settle();
  const html = env.element("root").innerHTML;
  assert.equal(env.mini.app.state.view, "wheel");
  assert.equal(html.split("<bdi>گردونه شانس</bdi>").length - 1, 1);
  assert.ok(!html.includes('<h2 class="card-title">چرخ شانس</h2>'), "the card does not repeat the title");
  assert.ok(html.includes("۲ چرخش رایگان"));
  assert.equal(html.split('data-action="wheel-spin"').length - 1, 1);
  assert.ok(html.includes("باشگاه"), "back goes to the club");
});

test("a wheel switched off since launch shows an empty state instead of a blank screen", async () => {
  const { env } = await boot({ customer: { wheel: { enabled: true, free_spins: 0 } }, wheelBody: wheel({ enabled: false }) });
  env.mini.app.go("wheel");
  await settle();
  assert.ok(env.element("root").innerHTML.includes("گردونه شانس الان فعال نیست"));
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
  console.log(`Mini App wheel screen: ${tests.length} checks passed`);
})().catch((err) => { console.error(err); process.exit(1); });
