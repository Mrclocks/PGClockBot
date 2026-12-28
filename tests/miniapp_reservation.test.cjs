"use strict";
// Mini App plan reservation: offered only when allowed, hostile names escaped, one payment per double tap.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle } = require("./miniapp_env.cjs");

const HOSTILE = "<img src=x onerror=alert(1)>";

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
  return { id: 7, username: "svc", status: "active", status_fa: "فعال", traffic: "1 از 10 گیگ", traffic_pct: 10,
    expire_days_label: "۵ روز", subscription_url: "https://sub.example.com/sub/token", addons_allowed: false,
    is_cancelled: false, cancellation_pending: false, reservation_allowed: true, ...(extra || {}) };
}

function offer() {
  return { offered: true, reservation: null, blocked_reason: null, other_category_warning: "دستهٔ دیگر",
    wallet: 1000, plans: [{ id: 3, name: HOSTILE, price: 300, other_category: false },
      { id: 4, name: "unlimited", price: 400, other_category: true }] };
}

function routes(state) {
  return async (method, url, body) => {
    if (url === "/api/mini/me") return { status: 200, body: me() };
    if (url === "/api/mini/service/7") return { status: 200, body: { service: service(state.detail) } };
    if (url === "/api/mini/service/7/reservation" && method === "GET") return { status: 200, body: state.offer };
    if (url === "/api/mini/service/7/reservation" && method === "POST") {
      state.posts.push(body);
      return { status: 200, body: { ok: true } };
    }
    if (url === "/api/mini/service/7/reservation/quote") {
      state.quotes = [...(state.quotes || []), body];
      return state.refuse ? { status: 400, body: { detail: state.refuse } } : { status: 200, body: { price: 240, discount: 60, code: "SAVE20" } };
    }
    if (url.startsWith("/api/mini/services")) return { status: 200, body: { items: [service()], next_before_id: null } };
    return { status: 404, body: { detail: "not found" } };
  };
}

function payForm(price) {
  const button = trigger({});
  const attrs = { "data-form": "reservation", "data-id": "7", "data-plan": "3", "data-price": String(price) };
  return { getAttribute: (name) => (name in attrs ? attrs[name] : null), querySelector: () => button, elements: {} };
}

async function boot(state, confirm) {
  const env = loadMiniApp({ routes: routes(state), confirm });
  env.mini.app.start();
  await settle();
  env.mini.app.go("service", { serviceId: 7 });
  await settle();
  return env;
}

function renderOnly() {
  return loadMiniApp({ routes: async () => ({ status: 404, body: {} }), telegram: false }).mini.render;
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("the plan list and the confirm step escape a hostile plan name", () => {
  const render = renderOnly();
  const list = render.reservationHtml(offer(), 7);
  assert.ok(!list.includes("<img"), "the plan name is escaped in the list");
  assert.ok(list.includes('data-action="reservation-pick" data-id="7" data-plan="3"'));
  assert.ok(list.includes("دستهٔ دیگر"), "a plan from another category is marked");
  const confirm = render.reservationConfirmHtml(offer(), 7, 3);
  assert.ok(!confirm.includes("<img"), "the plan name is escaped in the confirm step");
  assert.ok(confirm.includes('data-form="reservation" data-id="7" data-plan="3" data-price="300"'));
  assert.ok(render.reservationConfirmHtml(offer(), 7, 4).includes('role="alert"'), "the other-category warning shows");
  assert.ok(!render.reservationConfirmHtml(offer(), 7, 99).includes("<form"), "an unknown plan has no form");
});

test("an open reservation shows its cancel form, and a blocked one points to automatic renewal", () => {
  const render = renderOnly();
  const open = render.reservationHtml({ offered: true, reservation: { plan_name: HOSTILE, amount: 300,
    status_label: "در انتظار", other_category: false, can_cancel: true } }, 7);
  assert.ok(!open.includes("<img") && open.includes('data-form="reservation-cancel" data-id="7"'));
  const blocked = render.reservationHtml({ offered: true, blocked_reason: HOSTILE, plans: [] }, 7);
  assert.ok(!blocked.includes("<img") && blocked.includes('data-action="automation" data-id="7"'));
  assert.ok(!blocked.includes("<form"), "nothing can be paid while blocked");
  assert.ok(!render.reservationHtml({ offered: false, message: HOSTILE }, 7).includes("<img"));
});

test("the detail lists the action only when the server allows it", async () => {
  const allowed = await boot({ offer: offer(), posts: [] });
  assert.ok(allowed.element("root").innerHTML.includes('data-action="reservation" data-id="7"'));
  const denied = await boot({ offer: offer(), posts: [], detail: { reservation_allowed: false } });
  assert.ok(!denied.element("root").innerHTML.includes('data-action="reservation"'));
});

test("a double tap pays once, sends the price shown, and a declined confirm pays nothing", async () => {
  const state = { offer: offer(), posts: [] };
  let answer = false;
  const env = await boot(state, () => answer);
  await env.mini.app.ACTIONS.reservation(trigger({ "data-id": 7 }));
  await settle();
  await env.mini.app.submitForm(payForm(300));
  await settle();
  assert.equal(state.posts.length, 0, "nothing is paid without the customer's confirm");
  answer = true;
  const target = payForm(300);
  await Promise.all([env.mini.app.submitForm(target), env.mini.app.submitForm(target)]);
  await settle();
  assert.equal(state.posts.length, 1, "two taps pay once");
  assert.deepEqual(state.posts[0], { plan_id: 3, price: 300 });
  await env.mini.app.submitForm(payForm("abc"));
  await settle();
  assert.equal(state.posts.length, 1, "a broken price is never sent");
});

test("the code field follows the shop's switch, and an accepted code sets the price that is paid", () => {
  const render = renderOnly();
  const open = { ...offer(), discount_code_enabled: true };
  assert.ok(!render.reservationConfirmHtml(offer(), 7, 3).includes("reservation-code"), "no field while codes are off");
  assert.ok(render.reservationConfirmHtml(open, 7, 3).includes('data-form="reservation-code" data-id="7" data-plan="3"'));
  const quoted = render.reservationConfirmHtml(open, 7, 3, { price: 240, discount: 60, code: HOSTILE });
  assert.ok(!quoted.includes("<img") && !quoted.includes("reservation-code"), "the code is escaped and the field is gone");
  assert.ok(quoted.includes('data-price="240"'));
});

test("applying a code asks the server and paying sends the code with its price", async () => {
  const state = { offer: { ...offer(), discount_code_enabled: true }, posts: [] };
  const env = await boot(state, () => true);
  await env.mini.app.ACTIONS.reservation(trigger({ "data-id": 7 }));
  await settle();
  const button = trigger({});
  const attrs = { "data-form": "reservation-code", "data-id": "7", "data-plan": "3" };
  await env.mini.app.submitForm({
    getAttribute: (name) => (name in attrs ? attrs[name] : null), querySelector: () => button,
    elements: { code: { value: " save20 " } },
  });
  await settle();
  assert.deepEqual(state.quotes, [{ plan_id: 3, code: "save20" }]);
  const form = payForm(240);
  const read = form.getAttribute;
  form.getAttribute = (name) => (name === "data-code" ? "SAVE20" : read(name));
  await env.mini.app.submitForm(form);
  await settle();
  assert.deepEqual(state.posts, [{ plan_id: 3, price: 240, code: "SAVE20" }]);
});

test("an automatic renewal plan of another category is marked and explained", () => {
  const render = renderOnly();
  const data = (other) => ({ actions: [{ action: "renew", choices: [{ id: 3, name: "x", price: 1, other_category: other }] }] });
  assert.ok(render.automationHtml(data(true), 7).includes("از نو شروع"));
  assert.ok(!render.automationHtml(data(false), 7).includes("از نو شروع"));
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
  console.log(`Mini App reservation: ${tests.length} checks passed`);
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
