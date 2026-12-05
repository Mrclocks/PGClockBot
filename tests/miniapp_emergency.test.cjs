"use strict";
// Mini App emergency service: offered only when allowed, one request per double tap, Persian numbers.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle } = require("./miniapp_env.cjs");

const HOSTILE = "<img src=x onerror=alert(1)>";
const NEW_URL = "https://sub.example.com/sub/new-token";

function me() {
  return {
    persona: "user", commerce_allowed: true, currency: "تومان", panel_base: "https://panel.example.com",
    nav: [{ id: "home", label: "خانه", icon: "home" }, { id: "services", label: "سرویس‌ها", icon: "svc" }],
    user: { id: 1, name: "u", role: "user" },
    customer: { wallet: 0, wallet_pay_enabled: true, qr_enabled: true, commerce_allowed: true,
      home: { service_count: 1, attention: [], recent: [] } },
  };
}

function service(extra) {
  return { id: 7, username: HOSTILE, status: "active", status_fa: "فعال", traffic: "1 از 10 گیگ", traffic_pct: 10,
    expire_days_label: "۵ روز", subscription_url: "https://sub.example.com/sub/old-token", addons_allowed: false,
    is_cancelled: false, cancellation_pending: false, link_reset_allowed: false, emergency_allowed: true, ...(extra || {}) };
}

function routes(state) {
  return async (method, url) => {
    if (url === "/api/mini/me") return { status: 200, body: me() };
    if (url === "/api/mini/service/7") return { status: 200, body: { service: service(state.detail) } };
    if (url === "/api/mini/service/7/emergency" && method === "GET") return { status: 200, body: state.offer };
    if (url === "/api/mini/service/7/emergency" && method === "POST") {
      state.posts += 1;
      return { status: 200, body: state.result };
    }
    if (url.startsWith("/api/mini/services")) return { status: 200, body: { items: [service()], next_before_id: null } };
    return { status: 404, body: { detail: "not found" } };
  };
}

function form() {
  const button = trigger({});
  return { getAttribute: (name) => (name === "data-form" ? "emergency" : name === "data-id" ? "7" : null),
    querySelector: () => button, elements: {} };
}

async function boot(state, confirm) {
  const env = loadMiniApp({ routes: routes(state), confirm });
  env.mini.app.start();
  await settle();
  env.mini.app.go("service", { serviceId: 7 });
  await settle();
  return env;
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("the offer shows the gift in Persian digits; no form when not offered", () => {
  const env = loadMiniApp({ routes: async () => ({ status: 404, body: {} }), telegram: false });
  const { render } = env.mini;
  const open = render.emergencyHtml({ offered: true, gb: 2, hours: 24, cooldown_days: 30 }, 7);
  assert.ok(open.includes('data-form="emergency" data-id="7"') && open.includes("۲ گیگ") && open.includes("۳۰ روز"));
  assert.ok(!render.emergencyHtml({ offered: false }, 7).includes("<form"));
  assert.ok(open.includes("رایگان"));
  assert.ok(render.emergencyHtml({ offered: true, gb: 1, hours: 1, cooldown_days: 1, price: 50000 }, 7).includes("کیف پول"));
});

test("the detail lists the action only when the server allows it", async () => {
  const allowed = await boot({ offer: {}, result: {}, posts: 0 });
  assert.ok(allowed.element("root").innerHTML.includes('data-action="emergency" data-id="7"'));
  const denied = await boot({ offer: {}, result: {}, posts: 0, detail: { emergency_allowed: false } });
  assert.ok(!denied.element("root").innerHTML.includes('data-action="emergency"'));
});

test("a double tap sends one request and the sheet says what happens next", async () => {
  const state = { offer: { offered: true, gb: 1, hours: 24, cooldown_days: 30, price: 0 }, result: { status: "pending" }, posts: 0 };
  const env = await boot(state);
  await env.mini.app.ACTIONS.emergency(trigger({ "data-id": 7 }));
  await settle();
  const target = form();
  await Promise.all([env.mini.app.submitForm(target), env.mini.app.submitForm(target)]);
  await settle();
  assert.equal(state.posts, 1);
  assert.ok(env.element("sheet-body").innerHTML.includes("بعد از تأیید"));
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
  console.log(`Mini App emergency: ${tests.length} checks passed`);
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
