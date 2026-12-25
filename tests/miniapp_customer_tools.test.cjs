"use strict";
// Mini App customer tools: order history paging, a service nickname, the alert switch and the FAQ, all escaped.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle } = require("./miniapp_env.cjs");

const HOSTILE = "<img src=x onerror=alert(1)>";

function me() {
  return {
    persona: "user", commerce_allowed: true, currency: "تومان", panel_base: "",
    nav: [{ id: "home", label: "خانه", icon: "home" }, { id: "services", label: "سرویس‌ها", icon: "svc" },
      { id: "account", label: "حساب", icon: "account" }],
    user: { id: 1, name: "u", role: "user" },
    customer: { wallet: 0, wallet_pay_enabled: true, qr_enabled: true, commerce_allowed: true,
      home: { service_count: 1, attention: [], recent: [] } },
  };
}

function service(extra) {
  return { id: 7, username: "svc-7", display_name: null, alerts_muted: false, status: "active", status_fa: "فعال",
    traffic: "1 از 10 گیگ", traffic_pct: 10, subscription_url: "https://sub.example.com/sub/t", addons_allowed: false,
    is_cancelled: false, cancellation_pending: false, ...(extra || {}) };
}

const order = (id, extra) => ({ id, kind: "خرید", plan_name: "ماهانه", amount: 1000, status: "delivered",
  status_text: "تحویل شد", created_at: null, waiting_receipt: false, delayed: false, ...(extra || {}) });

function routes(state) {
  return async (method, url, body) => {
    if (url === "/api/mini/me") return { status: 200, body: me() };
    if (url === "/api/mini/service/7") return { status: 200, body: { service: service(state.detail) } };
    if (url === "/api/mini/service/7/name") {
      state.names.push(body);
      return state.nameReply || { status: 200, body: { display_name: body.name || null, message: "ok" } };
    }
    if (url === "/api/mini/service/7/alerts") {
      state.alerts.push(body);
      return { status: 200, body: { alerts_muted: !body.enabled, message: "ok" } };
    }
    if (url.startsWith("/api/mini/orders")) {
      state.orderCalls.push(url);
      return url.includes("before=") ? { status: 200, body: { items: [order(1)], next_before: null } }
        : { status: 200, body: { items: [order(3, { plan_name: HOSTILE }), order(2)], next_before: 2 } };
    }
    if (url.startsWith("/api/mini/services")) return { status: 200, body: { items: [service()], next_before_id: null } };
    return { status: 404, body: { detail: "not found" } };
  };
}

async function boot(state) {
  const s = { names: [], alerts: [], orderCalls: [], ...state };
  const env = loadMiniApp({ routes: routes(s) });
  env.mini.app.start();
  await settle();
  return { env, s };
}

function nameForm(value) {
  const button = trigger({});
  return { getAttribute: (n) => (n === "data-form" ? "service-name" : n === "data-id" ? "7" : null),
    querySelector: () => button, elements: { name: { value } } };
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("order rows escape the plan name, show a tone per state, and the hint only for a late order", () => {
  const { render } = loadMiniApp({ routes: async () => ({ status: 404, body: {} }), telegram: false }).mini;
  const html = render.ordersHtml([order(3, { plan_name: HOSTILE, status: "rejected", status_text: HOSTILE }),
    order(4, { status: "paid", status_text: "در حال آماده‌سازی", delayed: true })], true);
  assert.ok(!html.includes("<img"), "hostile text is escaped");
  assert.ok(html.includes("is-danger"), "a rejected order is red");
  assert.equal((html.match(/بیش از معمول طول کشیده/g) || []).length, 1, "only the late order gets the hint");
  assert.ok(html.includes("#۳") && html.includes('data-action="orders-more"'));
  assert.ok(!render.ordersHtml([order(1)], false).includes("orders-more"), "no button without an older page");
  assert.ok(render.ordersHtml([], false).includes("هنوز سفارشی"), "an empty list explains itself");
});

test("the orders view loads the first page once, then the older page on demand", async () => {
  const { env, s } = await boot({});
  env.mini.app.go("orders");
  await settle();
  const root = env.element("root").innerHTML;
  assert.ok(root.includes("سفارش‌های من") && root.includes("#۳") && !root.includes("<img"));
  await Promise.all([env.mini.app.ACTIONS["orders-more"](trigger({})), env.mini.app.ACTIONS["orders-more"](trigger({}))]);
  await settle();
  assert.deepEqual(s.orderCalls, ["/api/mini/orders", "/api/mini/orders?before=2"], "a double tap loads one page");
  const after = env.element("root").innerHTML;
  assert.ok(after.includes("#۱") && !after.includes('data-action="orders-more"'), "the last page hides the button");
});

test("a nickname is shown escaped with the username kept beside it", () => {
  const { render } = loadMiniApp({ routes: async () => ({ status: 404, body: {} }), telegram: false }).mini;
  const named = render.serviceDetailHtml(service({ display_name: HOSTILE }), {});
  assert.ok(!named.includes("<img") && named.includes("&lt;img"), "the nickname is escaped");
  assert.ok(named.includes("svc-7"), "the panel username stays visible");
  assert.ok(named.includes("تغییر نام سرویس"));
  const form = render.serviceNameFormHtml(service({ display_name: HOSTILE }));
  assert.ok(!form.includes("<img") && form.includes('maxlength="32"') && form.includes("service-name-clear"));
  assert.ok(!render.serviceNameFormHtml(service()).includes("service-name-clear"), "nothing to clear without a name");
});

test("saving a name sends one request and updates the detail; a refused name keeps the old one", async () => {
  const { env, s } = await boot({});
  env.mini.app.go("service", { serviceId: 7 });
  await settle();
  const form = nameForm("  گوشی  ");
  await Promise.all([env.mini.app.submitForm(form), env.mini.app.submitForm(form)]);
  await settle();
  assert.deepEqual(s.names, [{ name: "گوشی" }], "two taps send one save, trimmed");
  assert.ok(env.element("root").innerHTML.includes("گوشی"));
  s.nameReply = { status: 400, body: { detail: "نام سرویس حداکثر ۳۲ نویسه است" } };
  await env.mini.app.submitForm(nameForm("x".repeat(40)));
  await settle();
  assert.ok(env.element("root").innerHTML.includes("گوشی"), "the saved name stays");
  assert.ok(env.toasts.some((t) => String(t.textContent).includes("۳۲")), "the reason is shown");
});

test("the alert switch reflects the saved state and is hidden on a cancelled service", async () => {
  const { render } = loadMiniApp({ routes: async () => ({ status: 404, body: {} }), telegram: false }).mini;
  assert.ok(render.serviceDetailHtml(service(), {}).includes('role="switch" aria-checked="true"'));
  assert.ok(render.serviceDetailHtml(service({ alerts_muted: true }), {}).includes('aria-checked="false"'));
  assert.ok(!render.serviceDetailHtml(service({ is_cancelled: true }), {}).includes('data-action="service-alerts"'));
  const { env, s } = await boot({});
  env.mini.app.go("service", { serviceId: 7 });
  await settle();
  await env.mini.app.ACTIONS["service-alerts"](trigger({ "data-id": 7 }));
  await settle();
  assert.deepEqual(s.alerts, [{ enabled: false }], "the first tap turns the alerts off");
  assert.ok(env.element("root").innerHTML.includes('aria-checked="false"'));
  await env.mini.app.ACTIONS["service-alerts"](trigger({ "data-id": 7 }));
  await settle();
  assert.deepEqual(s.alerts[1], { enabled: true }, "the next tap turns them back on");
});

test("the FAQ is an escaped accordion above the support card and absent when empty", () => {
  const { render } = loadMiniApp({ routes: async () => ({ status: 404, body: {} }), telegram: false }).mini;
  const html = render.supportHtml({ text: "", contacts: [], tickets: [], faq: [{ id: 1, question: HOSTILE, answer: HOSTILE }] });
  assert.ok(html.indexOf("faq-item") < html.indexOf('aria-label="پشتیبانی"'), "questions come first");
  assert.ok(!html.includes("<img") && html.includes("<details"));
  assert.ok(!render.supportHtml({ text: "", contacts: [], tickets: [], faq: [] }).includes("faq-item"));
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
  console.log(`Mini App customer tools: ${tests.length} checks passed`);
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
