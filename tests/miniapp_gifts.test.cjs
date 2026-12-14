"use strict";
// Mini App invite gifts: escaped text, a service is picked before anything is sent, one apply per tap, no retry.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle } = require("./miniapp_env.cjs");

const HOSTILE = "<img src=x onerror=alert(1)>";
const ME = {
  persona: "user", commerce_allowed: true, currency: "تومان", panel_base: "",
  nav: [{ id: "home", label: "خانه", icon: "home" }, { id: "account", label: "حساب", icon: "account" }],
  user: { id: 1, name: "a" },
  customer: { wallet: 0, wallet_pay_enabled: true, qr_enabled: true, commerce_allowed: true, home: { service_count: 0, attention: [], recent: [] } },
};
const CLUB = { club: {
  enabled: true, points: 0, tier: null, month_points: 0,
  referral: { code: "R", link: "https://t.me/ClockBot?start=ref_R", invited: 0, earned_points: 0 },
  rewards: [], services: [], discounts: [], history: [], history_more: false,
} };
const GIFT = { id: 4, label: "5 گیگابایت", kind: "volume", source: HOSTILE, status: "available", status_label: "آمادهٔ استفاده",
  available_at: "2026-12-01T00:00:00+00:00", expires_at: "2026-12-30T00:00:00+00:00" };
const WAITING = { ...GIFT, id: 5, status: "pending", status_label: "در انتظار" };
const SERVICE = { ...GIFT, id: 6, label: HOSTILE, kind: "service", is_service: true };

function router(overrides, gifts) {
  return async (method, url, body) => {
    for (const [pattern, handler] of overrides || []) if (pattern.test(method + " " + url)) return handler(body, url);
    if (url === "/api/mini/me") return { status: 200, body: ME };
    if (url === "/api/mini/club") return { status: 200, body: CLUB };
    if (url === "/api/mini/gifts") return { status: 200, body: { gifts: gifts || [GIFT, WAITING] } };
    if (url === "/api/mini/gifts/4/services") return { status: 200, body: { gift: GIFT, services: [{ id: 10, name: HOSTILE }] } };
    if (url.startsWith("/api/mini/activity")) return { status: 200, body: { items: [] } };
    return { status: 404, body: { detail: "پیدا نشد" } };
  };
}

async function boot(overrides, { gifts, confirm } = {}) {
  const env = loadMiniApp({ routes: router(overrides, gifts) });
  env.context.Telegram.WebApp.showConfirm = (_message, done) => done(confirm === undefined ? true : confirm);
  env.mini.app.start();
  await settle();
  env.mini.app.go("club");
  await settle();
  return env;
}

const applies = (env) => env.calls.filter((c) => c.method === "POST" && /\/api\/mini\/gifts\/\d+\/apply/.test(c.url));
const claims = (env) => env.calls.filter((c) => c.method === "POST" && /\/api\/mini\/gifts\/\d+\/claim/.test(c.url));
const giftReads = (env) => env.calls.filter((c) => c.url === "/api/mini/gifts").length;

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("club screen lists gifts escaped, with a button only on a usable gift", async () => {
  const env = await boot();
  const html = env.element("root").innerHTML;
  assert.ok(html.includes("هدیه‌های من"));
  assert.ok(html.includes("&lt;img") && !html.includes("<img src=x"));
  assert.equal((html.match(/data-action="use-gift"/g) || []).length, 1);
  assert.ok(html.includes('data-action="use-gift" data-id="4"'));
});

test("no gifts means no card", async () => {
  const env = await boot([], { gifts: [] });
  assert.ok(!env.element("root").innerHTML.includes("هدیه‌های من"));
});

test("a gift asks for the service first and sends only its id", async () => {
  const env = await boot([[/POST \/api\/mini\/gifts\/4\/apply/, () => ({ status: 200, body: { review: false, message: "ok" } })]]);
  await env.mini.app.ACTIONS["use-gift"](trigger({ "data-id": 4 }));
  await settle();
  const sheet = env.element("sheet-body").innerHTML;
  assert.ok(sheet.includes('data-action="apply-gift" data-id="4" data-service="10"'));
  assert.ok(sheet.includes("&lt;img") && !sheet.includes("<img src=x"));
  assert.equal(applies(env).length, 0, "nothing is applied before a service is picked");
  await env.mini.app.ACTIONS["apply-gift"](trigger({ "data-id": 4, "data-service": 10 }));
  await settle();
  assert.deepEqual(applies(env).map((c) => c.body), [{ service_id: 10 }]);
  assert.equal(giftReads(env), 2, "the gifts are read again after applying");
});

test("declining the confirmation sends nothing", async () => {
  const env = await boot([], { confirm: false });
  await env.mini.app.ACTIONS["apply-gift"](trigger({ "data-id": 4, "data-service": 10 }));
  await settle();
  assert.equal(applies(env).length, 0);
});

test("a lost answer is never retried; the gifts are read again instead", async () => {
  const env = await boot([[/POST \/api\/mini\/gifts\/4\/apply/, () => { throw new Error("network"); }]]);
  await env.mini.app.ACTIONS["apply-gift"](trigger({ "data-id": 4, "data-service": 10 }));
  await settle();
  assert.equal(applies(env).length, 1);
  assert.equal(giftReads(env), 2);
});

test("hand-made ids are ignored", async () => {
  const env = await boot();
  await env.mini.app.ACTIONS["apply-gift"](trigger({ "data-id": "4x", "data-service": 10 }));
  await env.mini.app.ACTIONS["apply-gift"](trigger({ "data-id": 4, "data-service": -1 }));
  await settle();
  assert.equal(applies(env).length, 0);
});

test("a service gift is received in one tap, escaped, without picking a service", async () => {
  const env = await boot([[/POST \/api\/mini\/gifts\/6\/claim/, () => ({ status: 200, body: { review: false, service_id: 9, message: "ok" } })]],
    { gifts: [SERVICE] });
  const html = env.element("root").innerHTML;
  assert.ok(html.includes('data-action="claim-gift" data-id="6"'));
  assert.ok(!html.includes('data-action="use-gift"'));
  assert.ok(!html.includes("<img src=x"));
  await env.mini.app.ACTIONS["claim-gift"](trigger({ "data-id": 6 }));
  await settle();
  assert.equal(claims(env).length, 1);
  assert.equal(giftReads(env), 2, "the gifts are read again after receiving");
});

test("receiving a service gift is never retried and needs confirmation", async () => {
  const declined = await boot([], { gifts: [SERVICE], confirm: false });
  await declined.mini.app.ACTIONS["claim-gift"](trigger({ "data-id": 6 }));
  await settle();
  assert.equal(claims(declined).length, 0);
  const lost = await boot([[/POST \/api\/mini\/gifts\/6\/claim/, () => { throw new Error("network"); }]], { gifts: [SERVICE] });
  await lost.mini.app.ACTIONS["claim-gift"](trigger({ "data-id": 6 }));
  await lost.mini.app.ACTIONS["claim-gift"](trigger({ "data-id": "6x" }));
  await settle();
  assert.equal(claims(lost).length, 1);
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
  console.log(`Mini App gifts: ${tests.length} checks passed`);
})().catch((err) => { console.error(err); process.exit(1); });
