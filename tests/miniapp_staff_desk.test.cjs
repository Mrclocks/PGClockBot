"use strict";
// Mini App staff desk and «امروز»: in-app entry only when allowed, escaping, tabs, one reply per tap, canned text, closing.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle, STAFF_NAV, staffDesk } = require("./miniapp_env.cjs");

const HOSTILE = "<img src=x onerror=alert(1)>";
const NAV = {
  admin: STAFF_NAV,
  reseller: STAFF_NAV,
};
const me = (persona) => ({
  persona, nav: NAV[persona], user: { id: 1, name: "a" }, currency: "تومان", panel_base: "https://panel.example.com",
  commerce_allowed: persona !== "admin",
  customer: { wallet: 0, wallet_pay_enabled: false, qr_enabled: false, commerce_allowed: persona !== "admin", home: { service_count: 0, attention: [], recent: [] } },
});
const ops = (canTickets, today) => ({
  stats: {}, can_review: false, can_tickets: canTickets, ...staffDesk({ tickets: 3 }),
  today: today === undefined ? { revenue: 250000, orders: 4, yesterday: 200000, change_pct: 25 } : today,
  shop: { bot_username: "shop_bot", active: true },
});
const thread = (over) => ({
  id: 10, subject: HOSTILE, status: "open", status_fa: "باز", customer: HOSTILE, is_closed: false, reply_max: 3500,
  messages: [
    { id: 1, from_staff: false, internal: false, body: HOSTILE, created_at: null, attachment: false },
    { id: 2, from_staff: true, internal: true, body: "یادداشت", created_at: null, attachment: false },
  ],
  canned: [{ id: 5, title: HOSTILE, body: "سلام علی" }],
  ...(over || {}),
});

function router(s) {
  return async (method, url, body) => {
    s.calls.push([method, url, body]);
    for (const [pattern, handler] of s.overrides || []) if (pattern.test(method + " " + url)) return handler(body, url);
    if (url === "/api/mini/me") return { status: 200, body: me(s.persona || "admin") };
    if (url === "/api/mini/ops") return { status: 200, body: ops(s.canTickets !== false, s.today) };
    if (url.startsWith("/api/mini/desk/tickets?")) {
      const answered = url.includes("tab=answered");
      if (url.includes("before=")) return { status: 200, body: { items: [{ id: 3, subject: "قدیمی", customer: "c", updated_at: null }], next_before: null } };
      return { status: 200, body: answered ? { items: [], next_before: null }
        : { items: [{ id: 10, subject: HOSTILE, customer: HOSTILE, status: "open", updated_at: null }], next_before: 10 } };
    }
    if (url === "/api/mini/desk/tickets/10") return { status: 200, body: s.thread || thread() };
    if (url === "/api/mini/desk/tickets/10/reply") return { status: 200, body: { ok: true, repeated: false, message: "پاسخ ثبت شد" } };
    if (url === "/api/mini/desk/tickets/10/close") return { status: 200, body: { ok: true, closed: true, message: "تیکت بسته شد" } };
    return { status: 404, body: { detail: "پیدا نشد" } };
  };
}

async function boot(extra, confirm = true) {
  const s = { calls: [], ...(extra || {}) };
  const env = loadMiniApp({ routes: router(s) });
  env.context.Telegram.WebApp.showConfirm = (_message, done) => done(confirm);
  env.mini.app.start();
  await settle();
  return { env, s };
}

async function open(env, view, opts) {
  env.mini.app.go(view, opts);
  await settle();
  return env.element("root").innerHTML;
}

const posts = (s, url) => s.calls.filter(([m, u]) => m === "POST" && u === url);
const deskReads = (s) => s.calls.filter(([, u]) => u.startsWith("/api/mini/desk/tickets?")).map(([, u]) => u);

function replyForm(text) {
  const button = trigger({});
  return { getAttribute: (n) => (n === "data-form" ? "desk-reply" : n === "data-id" ? "10" : null),
    querySelector: () => button, elements: { body: { value: text } } };
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("the dashboard shows today against yesterday and opens tickets in the app only when allowed", async () => {
  let { env } = await boot();
  let html = env.element("root").innerHTML;
  assert.ok(html.includes("▲ ۲۵٪ نسبت به دیروز") && html.includes("فروش امروز") && html.includes("۴ سفارش"));
  assert.match(html, /data-action="customers-tab" data-tab="support"/);
  assert.ok(html.includes("۳ تیکت باز"));
  ({ env } = await boot({ canTickets: false, today: { revenue: 0, orders: 0, yesterday: 0, change_pct: null } }));
  html = env.element("root").innerHTML;
  assert.ok(!html.includes('data-action="customers-tab"'), "without a desk the tickets row goes to the panel");
  assert.ok(html.includes('data-path="/tickets"') && !html.includes("نسبت به دیروز"));
});

test("the report shows the panel's period, four figures and change", async () => {
  const report = (body, url) => ({ status: 200, body: { period: url.split("period=")[1], change_pct: -34, revenue: 15110000, delivered: 25, orders: 42,
    avg_order: 604400, new_users: 12, days: [], methods: [{ label: HOSTILE, amount: 5 }] } });
  const { env } = await boot({ persona: "reseller", overrides: [[/GET .*\/staff\/report/, report]] });
  await open(env, "finance");
  env.mini.app.ACTIONS["finance-tab"](trigger({ "data-tab": "report" }));
  await settle();
  let html = env.element("root").innerHTML;
  assert.match(html, /is-danger">▼ ۳۴٪ نسبت به هفتهٔ قبل/);
  assert.match(html, /data-tab="week" aria-pressed="true">۷ روز/);
  for (const words of ["درآمد", "فروش تحویل‌شده", "از ۴۲ سفارش ثبت‌شده", "میانگین هر فروش", "کاربر جدید"]) assert.ok(html.includes(words), words);
  env.mini.app.ACTIONS["staff-period"](trigger({ "data-tab": "month" }));
  await settle();
  html = env.element("root").innerHTML;
  assert.match(html, /data-tab="month" aria-pressed="true"/);
  assert.ok(html.includes("نسبت به ماه قبل") && html.includes("۳۰ روز اخیر") && !html.includes("<img src=x"));
});

test("the areas have the panel's tabs in its order, and «منتظر» counts all the waiting money work", async () => {
  const desk = staffDesk({ pending: 29, delivery: 17, tickets: 5 });
  const body = { stats: {}, can_review: true, can_tickets: true, ...desk, rights: { ...desk.rights, resellers: true }, today: null, shop: null };
  const { env } = await boot({ overrides: [[/GET \/api\/mini\/ops/, () => ({ status: 200, body })]] });
  const tabs = (html) => Array.from(html.matchAll(/data-tab="(\w+)" aria-pressed="\w+">([^<]*)(?:<span class="count" aria-hidden="true">([^<]*))?/g), ([, id, label, count]) => [id, label, count || ""]);
  assert.deepEqual(tabs(await open(env, "customers")), [["users", "کاربران", ""], ["resellers", "نمایندگان", ""], ["support", "پشتیبانی", "۵"]]);
  assert.deepEqual(tabs(await open(env, "finance"))[0], ["waiting", "منتظر", "۴۶"]);
  assert.ok((await open(env, "home")).includes('class="head-count" aria-hidden="true">۳<'), "the bell counts its rows");
});

test("the desk list escapes text, pages with its cursor and switches tabs", async () => {
  const { env, s } = await boot();
  env.mini.app.ACTIONS["customers-tab"](trigger({ "data-tab": "support" }));
  await settle();
  let html = env.element("root").innerHTML;
  assert.ok(html.includes("&lt;img") && !html.includes("<img src=x"));
  assert.ok(html.includes("منتظر پاسخ") && html.includes('data-action="desk-filter"'));
  env.mini.app.ACTIONS["desk-more"]();
  env.mini.app.ACTIONS["desk-more"]();
  await settle();
  assert.ok(env.element("root").innerHTML.includes("قدیمی"));
  env.mini.app.ACTIONS["desk-filter"]();
  assert.match(env.element("sheet-body").innerHTML, /data-id="waiting" aria-pressed="true"/);
  env.mini.app.ACTIONS["desk-tab"]({ getAttribute: () => "answered" });
  await settle();
  html = env.element("root").innerHTML;
  assert.ok(html.includes("تیکت پاسخ‌داده‌ای باز نیست") && html.includes("پاسخ‌داده‌شده"));
  env.mini.app.ACTIONS["desk-tab"]({ getAttribute: () => "<script>" });
  assert.deepEqual(deskReads(s), ["/api/mini/desk/tickets?tab=waiting", "/api/mini/desk/tickets?tab=waiting&before=10",
    "/api/mini/desk/tickets?tab=answered"]);
});

test("the thread escapes every text, marks notes, and a canned reply fills the box", async () => {
  const { env } = await boot();
  const html = await open(env, "desk-ticket", { ticketId: 10 });
  assert.ok(html.includes("&lt;img") && !html.includes("<img src=x"));
  assert.ok(html.includes("is-note") && html.includes("یادداشت داخلی"));
  assert.equal(html.split('type="submit"').length - 1, 1, "one primary action");
  const box = { value: "", focus() {} };
  env.mini.app.ACTIONS["desk-canned"]({ getAttribute: () => "0", closest: () => ({ elements: { body: box } }) });
  assert.equal(box.value, "سلام علی");
  env.mini.app.ACTIONS["desk-canned"]({ getAttribute: () => "9", closest: () => ({ elements: { body: box } }) });
  assert.equal(box.value, "سلام علی", "an unknown canned reply changes nothing");
});

test("a double tap posts one reply and reads the thread again", async () => {
  let release;
  const gate = new Promise((done) => { release = done; });
  const { env, s } = await boot({ overrides: [[/POST \/api\/mini\/desk\/tickets\/10\/reply/, async () => { await gate;
    return { status: 200, body: { ok: true, repeated: false, message: "پاسخ ثبت شد" } }; }]] });
  await open(env, "desk-ticket", { ticketId: 10 });
  const reads = s.calls.filter(([, u]) => u === "/api/mini/desk/tickets/10").length;
  env.mini.app.submitForm(replyForm("پاسخ"));
  env.mini.app.submitForm(replyForm("پاسخ"));
  release();
  await settle();
  assert.equal(posts(s, "/api/mini/desk/tickets/10/reply").length, 1);
  assert.deepEqual(posts(s, "/api/mini/desk/tickets/10/reply")[0][2], { body: "پاسخ" });
  assert.equal(s.calls.filter(([, u]) => u === "/api/mini/desk/tickets/10").length, reads + 1);
  env.mini.app.submitForm(replyForm("   "));
  await settle();
  assert.equal(posts(s, "/api/mini/desk/tickets/10/reply").length, 1, "an empty reply is not sent");
});

test("closing asks first, and a closed ticket offers no reply", async () => {
  let { env, s } = await boot({}, false);
  await open(env, "desk-ticket", { ticketId: 10 });
  await env.mini.app.ACTIONS["desk-close"](trigger({ "data-id": "10" }));
  await settle();
  assert.equal(posts(s, "/api/mini/desk/tickets/10/close").length, 0, "a declined confirm closes nothing");
  ({ env, s } = await boot());
  await open(env, "desk-ticket", { ticketId: 10 });
  await env.mini.app.ACTIONS["desk-close"](trigger({ "data-id": "10" }));
  await settle();
  assert.equal(posts(s, "/api/mini/desk/tickets/10/close").length, 1);
  ({ env } = await boot({ thread: thread({ is_closed: true, status: "closed" }) }));
  const html = await open(env, "desk-ticket", { ticketId: 10 });
  assert.ok(!html.includes('data-form="desk-reply"') && !html.includes('data-action="desk-close"'));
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
  console.log(`Mini App staff desk: ${tests.length} checks passed`);
})().catch((err) => { console.error(err); process.exit(1); });
