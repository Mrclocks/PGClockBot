"use strict";
// Mini App service controls: rows only as offered, freeze with a confirm, the transfer link kept safe, import clears the secret.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle } = require("./miniapp_env.cjs");

const HOSTILE = "<img src=x onerror=alert(1)>";
const LINK = "https://t.me/pg_bot?start=tr_AbCdEf0123456789xyz";

function me() {
  return {
    persona: "user", commerce_allowed: true, currency: "تومان", panel_base: "",
    nav: [{ id: "home", label: "خانه", icon: "home" }, { id: "services", label: "سرویس‌ها", icon: "svc" }],
    user: { id: 1, name: "u", role: "user" },
    customer: { wallet: 0, wallet_pay_enabled: true, qr_enabled: true, commerce_allowed: true,
      home: { service_count: 1, attention: [], recent: [] } },
  };
}

function service(controls) {
  return { id: 7, username: "svc-7", status: "active", status_fa: "فعال", traffic: "1 از 10 گیگ", traffic_pct: 10,
    subscription_url: "https://sub.example.com/sub/t", addons_allowed: false, is_cancelled: false, cancellation_pending: false,
    controls: { transfer: "start", transfer_hours: 24, freeze: "pause", freeze_days: [3, 7], freeze_state: null, ...(controls || {}) } };
}

function routes(s) {
  return async (method, url, body) => {
    s.calls.push([method, url, body]);
    if (url === "/api/mini/me") return { status: 200, body: { ...me(), ...(s.sections ? { sections: s.sections } : {}) } };
    if (url === "/api/mini/service/7") return { status: 200, body: { service: service(s.controls) } };
    if (url === "/api/mini/service/7/freeze") return { status: 200, body: { frozen: true, message: "ok" } };
    if (url === "/api/mini/service/7/resume") return { status: 200, body: { resumed: true, message: "ok" } };
    if (url === "/api/mini/service/7/transfer") return { status: 200, body: { link: s.link || LINK, expires_at: null } };
    if (url === "/api/mini/service/7/transfer/cancel") return { status: 200, body: { cancelled: true, message: "ok" } };
    if (url === "/api/mini/services/import") return s.importReply || { status: 200, body: { outcome: "added", service_id: 7, message: "ok" } };
    if (url.startsWith("/api/mini/services")) return { status: 200, body: { items: s.items || [], next_before_id: null, can_import: s.canImport } };
    return { status: 404, body: { detail: "not found" } };
  };
}

async function boot(extra, confirm) {
  const s = { calls: [], ...(extra || {}) };
  const env = loadMiniApp({ routes: routes(s), confirm: confirm || (() => true) });
  env.context.Telegram.WebApp.openTelegramLink = (url) => env.calls.push({ method: "TG_LINK", url });
  env.mini.app.start();
  await settle();
  return { env, s };
}

async function openService(env) {
  env.mini.app.go("service", { serviceId: 7 });
  await settle();
}

const posts = (s, url) => s.calls.filter(([m, u]) => m === "POST" && u === url);

function form(kind, fields) {
  const button = trigger({});
  return { getAttribute: (n) => (n === "data-form" ? kind : n === "data-id" ? "7" : null),
    querySelector: () => button, elements: fields };
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("the detail lists only the controls the server offers", () => {
  const { render } = loadMiniApp({ routes: async () => ({ status: 404, body: {} }), telegram: false }).mini;
  const all = render.serviceDetailHtml(service(), {});
  assert.ok(all.includes('data-action="service-freeze"') && all.includes('data-action="service-transfer"'));
  const none = render.serviceDetailHtml(service({ transfer: null, freeze: null }), {});
  assert.ok(!none.includes("service-freeze") && !none.includes("service-transfer"));
  assert.ok(render.serviceDetailHtml(service({ transfer: "cancel" }), {}).includes('data-action="service-transfer-cancel"'));
});

test("a paused service says until when and offers resume; a pending change has no button", () => {
  const { render } = loadMiniApp({ routes: async () => ({ status: 404, body: {} }), telegram: false }).mini;
  const frozen = render.serviceDetailHtml(service({ freeze: "resume", transfer: null,
    freeze_state: { frozen: true, resume_by: "2026-12-10T10:00:00+00:00" } }), {});
  assert.ok(frozen.includes("سرویس متوقف است") && frozen.includes('data-action="service-resume"'));
  assert.ok(/class="state[^"]*"[^>]*>[^]*?متوقف/.test(frozen) && !/class="btn" data-action="renew"/.test(frozen), "going on is the main action");
  const pending = render.serviceDetailHtml(service({ freeze: null, freeze_state: { frozen: false, resume_by: null } }), {});
  assert.ok(pending.includes("در حال اعمال") && !pending.includes("service-resume"));
});

test("the freeze sheet offers only whole-day choices and sends the chosen days after a confirm", async () => {
  const { render } = loadMiniApp({ routes: async () => ({ status: 404, body: {} }), telegram: false }).mini;
  const sheet = render.freezeSheetHtml(service({ freeze_days: [3, HOSTILE, -1, 7] }));
  assert.equal((sheet.match(/name="days"/g) || []).length, 2, "junk choices are dropped");
  let answer = false;
  const { env, s } = await boot({}, () => answer);
  await openService(env);
  await env.mini.app.submitForm(form("service-freeze", { days: { value: "7" } }));
  await settle();
  assert.equal(posts(s, "/api/mini/service/7/freeze").length, 0, "nothing is sent without a confirm");
  answer = true;
  const f = form("service-freeze", { days: { value: "7" } });
  await Promise.all([env.mini.app.submitForm(f), env.mini.app.submitForm(f)]);
  await settle();
  assert.deepEqual(posts(s, "/api/mini/service/7/freeze").map(([, , b]) => b), [{ days: 7 }], "one request with a number");
});

test("resume asks first and sends one request", async () => {
  const { env, s } = await boot({ controls: { freeze: "resume", freeze_state: { frozen: true, resume_by: null } } });
  await openService(env);
  const button = trigger({ "data-id": 7 });
  await Promise.all([env.mini.app.ACTIONS["service-resume"](button), env.mini.app.ACTIONS["service-resume"](button)]);
  await settle();
  assert.equal(posts(s, "/api/mini/service/7/resume").length, 1);
});

test("a made transfer link is shown escaped, copied and shared from memory, never from the page", async () => {
  const { env, s } = await boot({});
  await openService(env);
  env.mini.app.ACTIONS["service-transfer"](trigger({ "data-id": 7 }));
  await env.mini.app.ACTIONS["service-transfer-make"](trigger({ "data-id": 7 }));
  await settle();
  const body = env.element("sheet-body").innerHTML;
  assert.ok(body.includes("tr_AbCdEf") && !body.includes('data-text'), "the link is on screen, not in an attribute");
  env.mini.app.ACTIONS["transfer-share"](trigger({ "data-id": 7 }));
  const share = env.calls.find((c) => c.method === "TG_LINK");
  assert.ok(share && share.url.startsWith("https://t.me/share/url?url=" + encodeURIComponent(LINK)));
  assert.equal(posts(s, "/api/mini/service/7/transfer").length, 1);
});

test("a link that is not a bot start link is never shown", async () => {
  const { render } = loadMiniApp({ routes: async () => ({ status: 404, body: {} }), telegram: false }).mini;
  for (const bad of ["javascript:alert(1)", "https://evil.example/?start=tr_x", LINK + "&x=" + HOSTILE]) {
    const html = render.transferSheetHtml(service(), { link: bad });
    assert.ok(!html.includes("evil") && !html.includes("<img") && !html.includes("javascript"), bad);
  }
});

test("cancelling a transfer link asks first", async () => {
  let answer = false;
  const { env, s } = await boot({ controls: { transfer: "cancel" } }, () => answer);
  await openService(env);
  await env.mini.app.ACTIONS["service-transfer-cancel"](trigger({ "data-id": 7 }));
  assert.equal(posts(s, "/api/mini/service/7/transfer/cancel").length, 0);
  answer = true;
  await env.mini.app.ACTIONS["service-transfer-cancel"](trigger({ "data-id": 7 }));
  await settle();
  assert.equal(posts(s, "/api/mini/service/7/transfer/cancel").length, 1);
});

test("the import button follows the server, and the link field is cleared on success and on refusal", async () => {
  const hidden = await boot({ canImport: false });
  hidden.env.mini.app.go("services");
  await settle();
  assert.ok(!hidden.env.element("svc-list").innerHTML.includes('data-action="service-import"'));
  const { env, s } = await boot({ canImport: true });
  env.mini.app.go("services");
  await settle();
  assert.ok(env.element("svc-list").innerHTML.includes('data-action="service-import"'));
  const field = { value: "https://sub.example.com/sub/secret" };
  await env.mini.app.submitForm(form("service-import", { link: field }));
  await settle();
  assert.equal(field.value, "", "the secret leaves the field after success");
  assert.equal(env.mini.app.state.view, "service", "an added service opens");
  s.importReply = { status: 400, body: { detail: "این لینک قابل افزودن نیست." } };
  const again = { value: "https://sub.example.com/sub/other" };
  await env.mini.app.submitForm(form("service-import", { link: again }));
  await settle();
  assert.equal(again.value, "", "and after a refusal");
  assert.equal(posts(s, "/api/mini/services/import").length, 2);
});

const ROW = { id: 7, username: "svc-7", status: "active", status_fa: "فعال", traffic: "1 از 10 گیگ", traffic_pct: 10 };

test("under the services, «add an old service» then «buy service», and no buy button where buying is off", async () => {
  const { env } = await boot({ canImport: true, items: [ROW] });
  env.mini.app.go("services");
  await settle();
  const html = env.element("svc-list").innerHTML;
  const add = html.indexOf('data-action="service-import"');
  const buy = html.indexOf('data-action="goto" data-view="shop"');
  assert.ok(add > 0 && buy > add, "the buy button follows the import button");
  const closed = await boot({ canImport: true, items: [ROW], sections: ["services"] });
  closed.env.mini.app.go("services");
  await settle();
  assert.ok(!closed.env.element("svc-list").innerHTML.includes('data-view="shop"'), "no buy button without the shop");
});

test("opening a form sheet does not focus its field, so no keyboard slides up with the sheet", async () => {
  const { env } = await boot({ canImport: true });
  const input = { focused: 0, focus() { this.focused += 1; } };
  env.element("sheet-body").querySelector = () => input;
  env.mini.app.ACTIONS["service-import"](trigger({}));
  await settle();
  assert.equal(env.mini.app.state.sheet.kind, "service-import");
  assert.equal(input.focused, 0, "the link field waits for a tap");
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
  console.log(`Mini App service controls: ${tests.length} checks passed`);
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
