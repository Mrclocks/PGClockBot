"use strict";
// Mini App brand and shortcuts: escaped shop text, safe logo and colour, shortcuts only for open sections.
const assert = require("node:assert/strict");
const { loadMiniApp, settle, STAFF_NAV, staffDesk } = require("./miniapp_env.cjs");

const HOSTILE = "<img src=x onerror=alert(1)>";
const KEY = "Ab3_-xY9Ab3_-xY9Ab3_-x";
const NAV = {
  user: [{ id: "home", label: "خانه", icon: "home" }, { id: "services", label: "سرویس‌ها", icon: "svc" },
    { id: "shop", label: "خرید", icon: "shop" }, { id: "account", label: "حساب", icon: "account" }],
  admin: STAFF_NAV,
};
const HOME = { service_count: 1, attention: [{ id: 7, username: "soon", status: "active", status_fa: "فعال", remaining_label: "۲ روز" }],
  recent: [{ id: 8, username: "svc", status: "active", status_fa: "فعال", remaining_label: "۹ روز" }] };

function me(persona, extra) {
  const commerce = persona !== "admin";
  return {
    persona, nav: NAV[persona], commerce_allowed: commerce, currency: "تومان", panel_base: "https://panel.example.com",
    user: { id: 1, name: "a" },
    brand: { name: HOSTILE, tagline: HOSTILE, logo_url: "", accent: "", notice: HOSTILE },
    customer: { wallet: 1000, wallet_pay_enabled: commerce, qr_enabled: true, commerce_allowed: commerce, home: commerce ? HOME : { service_count: 0, attention: [], recent: [] } },
    ...(extra || {}),
  };
}

const OPS = (canReview) => ({ stats: { revenue: 5 }, today: null, can_review: canReview, ...staffDesk({ pending: 1, label: HOSTILE }) });

async function boot(body, { pathname, canReview = true } = {}) {
  const env = loadMiniApp({
    pathname,
    routes: async (_method, url) => {
      if (url === "/api/mini/me") return { status: 200, body };
      if (url === "/api/mini/ops") return { status: 200, body: OPS(canReview) };
      return { status: 404, body: { detail: "پیدا نشد" } };
    },
  });
  const props = new Map();
  env.context.document.documentElement.style = {
    setProperty: (name, value) => props.set(name, value),
    removeProperty: (name) => props.delete(name),
  };
  env.props = props;
  env.mini.app.start();
  await settle();
  return env;
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("shop name, caption and notice are escaped", async () => {
  const env = await boot(me("user"));
  const html = env.element("root").innerHTML;
  assert.ok(!html.includes("<img src=x"), "no raw markup from shop text");
  assert.ok(html.split("&lt;img src=x").length - 1 >= 3, "name, caption and notice are shown escaped");
  assert.ok(html.includes("اطلاعیهٔ فروشگاه"));
});

test("an empty notice shows no banner", async () => {
  const env = await boot(me("user", { brand: { name: "Nova", tagline: "", logo_url: "", accent: "", notice: "  " } }));
  assert.ok(!env.element("root").innerHTML.includes("اطلاعیهٔ فروشگاه"));
});

test("only a saved profile photo is shown beside the shop's name; without one the name stands alone", async () => {
  for (const [logo, shown] of [
    ["/media/uploads/r5_bot_tg_photo_ab12.jpg", true], ["https://evil.example/x.jpg", false],
    ['/media/uploads/x.jpg" onerror="alert(1)', false], ["javascript:alert(1)", false], ["/media/uploads/../x.jpg", false], ["", false],
  ]) {
    const html = (await boot(me("user", { brand: { name: "Nova", logo_url: logo } }))).element("root").innerHTML;
    assert.ok(html.includes("<h1><bdi>Nova</bdi></h1>"));
    assert.equal(html.includes("data-brand-logo"), shown, logo);
    assert.equal(html.includes("<img"), shown, logo);
  }
});

test("a valid accent colour is applied, anything else keeps the default", async () => {
  let env = await boot(me("user", { brand: { name: "a", accent: "#f97316" } }));
  assert.equal(env.props.get("--brand-custom"), "#f97316");
  for (const bad of ["red", "#fff", "#123456;background:url(x)", "", null]) {
    env = await boot(me("user", { brand: { name: "a", accent: bad } }));
    assert.ok(!env.props.has("--brand-custom"), String(bad));
  }
});

test("a shop without a saved brand shows its own name", async () => {
  const body = me("user", { shop: { name: "Shop Name" } });
  delete body.brand;
  const env = await boot(body, { pathname: `/miniapp/s/${KEY}/` });
  assert.ok(env.element("root").innerHTML.includes("Shop Name"));
});

const PLACES = {
  buy: 'class="tile" data-action="goto" data-view="shop"',
  guides: 'class="tile" data-action="guides" data-id="7"',
  rewards: 'class="tile" data-action="goto" data-view="club"',
  support: 'class="head-btn" data-action="goto" data-view="support"',
  renew: 'data-action="renew" data-id="7"',
};

test("home shortcuts appear only when this Mini App has opened them, and act on the service ending soon", async () => {
  let env = await boot(me("user"));
  let html = env.element("root").innerHTML;
  for (const [name, markup] of Object.entries(PLACES)) assert.ok(html.includes(markup), `platform shows ${name}`);
  env = await boot(me("user", { sections: ["services", "shop"], shop: { name: "s" } }), { pathname: `/miniapp/s/${KEY}/` });
  html = env.element("root").innerHTML;
  for (const name of ["support", "rewards", "guides"]) assert.ok(!html.includes(PLACES[name]), `closed section hidden: ${name}`);
  assert.ok(html.includes(PLACES.buy) && html.includes(PLACES.renew));
});

test("every place the old home grid led to is still one or two taps away", async () => {
  const env = await boot(me("user"));
  const home = env.element("root").innerHTML;
  assert.ok(home.includes('data-view="account"') && home.includes('data-view="club"'));
  assert.ok(env.element("nav").innerHTML.includes('data-view="services"') && env.element("nav").innerHTML.includes('data-view="shop"'));
  env.mini.app.go("account");
  await settle();
  const account = env.element("root").innerHTML;
  for (const place of ['data-action="topup"', 'data-action="gift-code"', 'data-view="orders"', 'data-view="support"']) assert.ok(account.includes(place), place);
});

test("the codes shortcut opens the form itself where the club is closed", async () => {
  const env = await boot(me("user", { sections: ["services", "shop", "codes"], shop: { name: "s" } }), { pathname: `/miniapp/s/${KEY}/` });
  assert.ok(env.element("root").innerHTML.includes('class="tile" data-action="gift-code"'));
});

test("renewing from home needs a service and wallet payments", async () => {
  const customer = { wallet: 0, wallet_pay_enabled: false, qr_enabled: true, commerce_allowed: true };
  let env = await boot(me("user", { customer: { ...customer, home: HOME } }));
  assert.ok(!env.element("root").innerHTML.includes('data-action="renew"'), "no renew without wallet payments");
  env = await boot(me("user", { customer: { ...customer, wallet_pay_enabled: true, home: { service_count: 0, attention: [], recent: [] } } }));
  assert.ok(!env.element("root").innerHTML.includes('data-action="renew"'), "no renew without a service");
  assert.ok(env.element("root").innerHTML.includes("هنوز سرویسی ندارید."));
});

test("the staff home offers receipt review only to accounts that may review", async () => {
  let env = await boot(me("admin"));
  let html = env.element("root").innerHTML;
  assert.ok(/class="list-row is-two has-tile" data-action="finance-tab" data-tab="waiting"/.test(html));
  env.mini.app.go("settings");
  await settle();
  html = env.element("root").innerHTML;
  assert.ok(html.includes('data-action="open-panel" data-path="/texts"'));
  assert.ok(html.includes("&lt;img") && !html.includes("<img src=x"), "the labels of panel pages are escaped");
  env = await boot(me("admin"), { canReview: false });
  html = env.element("root").innerHTML;
  assert.ok(html.includes('data-action="open-panel" data-path="/finance?tab=waiting"'));
  assert.ok(!html.includes('data-action="topup"') && !html.includes('data-view="shop"'), "no commerce sections for admin");
});

test("everyone gets the tab bar; staff see the panel's areas on it, with what waits in each", async () => {
  let env = await boot(me("admin", { nav: STAFF_NAV.map((n) => (n.id === "finance" ? { ...n, badge: 46 } : n)) }));
  assert.equal(env.element("nav").hidden, false);
  assert.ok(!env.element("body").classList.contains("no-tabbar"));
  const tabs = env.element("nav").innerHTML;
  assert.deepEqual([...tabs.matchAll(/data-view="(\w+)"/g)].map((m) => m[1]), ["home", "customers", "finance", "store", "settings"]);
  assert.ok(tabs.includes('class="nav-count" aria-hidden="true">۴۶<') && tabs.split("nav-count").length === 2);
  env = await boot(me("user"));
  assert.equal(env.element("nav").hidden, false);
  assert.ok(!env.element("body").classList.contains("no-tabbar"));
  assert.ok(env.element("nav").innerHTML.includes('class="nav-btn is-active" data-action="goto" data-view="home"'));
});

test("switching tabs raises the new tab and settles the old one; screens inside a tab keep the bar", async () => {
  const env = await boot(me("user"));
  env.mini.app.go("services");
  const nav = env.element("nav");
  assert.ok(nav.innerHTML.includes('class="nav-btn is-active" data-action="goto" data-view="services"'));
  assert.ok(nav.innerHTML.includes('class="nav-btn is-leaving" data-action="goto" data-view="home"'));
  assert.ok(!nav.innerHTML.includes("is-primary"), "no tab is styled differently by itself");
  nav.innerHTML = "unchanged";
  env.mini.app.go("service", { serviceId: 8 });
  assert.equal(nav.innerHTML, "unchanged", "a service screen stays under the services tab without replaying the animation");
  env.mini.app.go("shop");
  assert.ok(nav.innerHTML.includes('class="nav-btn is-leaving" data-action="goto" data-view="services"'));
});

test("the rings show what is left, and amounts keep their own direction", async () => {
  const env = await boot(me("user"));
  const R = env.mini.render;
  const card = (s) => R.serviceCardHtml({ status: "active", ...s }, {}, { title: "s" });
  const rings = card({ traffic_left_of: "22 از 30 گیگ", traffic_pct: 27, expire_days: 12, plan_days: 30 });
  assert.ok(rings.includes('stroke-dasharray="73 100"') && rings.includes('stroke-dasharray="40 100"'));
  assert.ok(!card({ traffic_left_of: "0 از 30 گیگ", traffic_pct: 100 }).includes("ring-left"), "an empty ring");
  assert.ok(card({ traffic: "3 گیگ", traffic_pct: null }).includes("نامحدود"), "a full ring without a limit");
  const form = R.topupFormHtml({ methods: [{ key: "card", label: "card", needs_receipt: true }], presets: [50000], min_amount: 1000, max_amount: 9000 });
  assert.equal(form.split("<bdi>").length - 1, 3, "preset, minimum and maximum amounts are isolated");
});

test("last connection reads as a relative time; a week or more back, as a date", async () => {
  const env = await boot(me("user"));
  const { formatRelative } = env.mini.core;
  const now = Date.parse("2026-10-26T12:00:00Z");
  assert.equal(formatRelative("2026-10-26T11:59:40Z", now), "همین حالا");
  assert.equal(formatRelative("2026-10-26T11:55:00Z", now), "۵ دقیقه پیش");
  assert.equal(formatRelative("2026-10-25T10:00:00Z", now), "دیروز");
  assert.ok(formatRelative("2026-10-10T10:00:00Z", now).includes("۱۴۰۵"), "older moments show the Persian date");
  assert.equal(formatRelative("not a date", now), "");
});

test("days left turn amber within three days and red on the last day", async () => {
  const env = await boot(me("user"));
  const R = env.mini.render;
  const row = (days) => R.serviceRowHtml({ id: 1, username: "s", status: "active", expire_days: days, expire_days_label: "x" });
  assert.ok(row(1).includes('class="row-value is-danger"'));
  assert.ok(row(3).includes('class="row-value is-warn"'));
  assert.ok(row(10).includes('class="row-value"'));
  assert.ok(row(null).includes('class="row-value"'), "unlimited time stays neutral");
  assert.ok(R.serviceRowHtml({ id: 2, username: "g", status: "active", days_left: 2 }).includes('class="row-value is-warn"'));
});

test("the service screen leads with the traffic left, and falls back to the percentage left", async () => {
  const R = (await boot(me("user"))).mini.render;
  const base = { id: 1, username: "s", status: "active", traffic: "13.6 از 20 گیگ", traffic_pct: 68, subscription_url: "" };
  let html = R.serviceDetailHtml({ ...base, traffic_left_of: "6.4 از 20 گیگ" }, { walletPay: false, qr: false });
  assert.ok(html.includes("حجم مانده") && html.includes("۶٫۴") && html.includes("۲۰ گیگ"));
  html = R.serviceDetailHtml(base, { walletPay: false, qr: false });
  assert.ok(html.includes("۳۲٪") && html.includes('stroke-dasharray="32 100"'), "no remaining amount: the percentage is shown");
});

test("ticket numbers and reward amounts keep their direction; reward rows do not repeat the name", async () => {
  const env = await boot(me("user"));
  const R = env.mini.render;
  assert.ok(R.supportHtml({ text: "", contacts: [], tickets: [{ id: 12, subject: "x", status: "open", status_fa: "باز" }] }).includes("<bdi>#۱۲</bdi>"));
  const club = R.clubHtml({ enabled: true, points: 10, month_points: 0, tier: {}, referral: {}, discounts: [], history: [],
    rewards: [{ id: 1, name: "اعتبار کیف پول", type: "wallet_credit", value: 50000, cost: 2000, affordable: false }] }, { items: [], hasMore: false });
  assert.equal(club.split("اعتبار کیف پول").length - 1, 1, "the reward name appears once");
  assert.ok(club.includes("<bdi>۵۰٬۰۰۰\u00a0تومان</bdi>"));
});

test("tapping a tab gives a selection tick; other buttons that switch screens do not", async () => {
  const env = await boot(me("user"));
  let ticks = 0;
  env.context.Telegram.WebApp.HapticFeedback.selectionChanged = () => { ticks += 1; };
  const tab = { getAttribute: (n) => (n === "data-view" ? "services" : null), classList: { contains: (c) => c === "nav-btn" } };
  env.mini.app.ACTIONS.goto(tab);
  assert.equal(ticks, 1);
  env.mini.app.ACTIONS.goto({ getAttribute: (n) => (n === "data-view" ? "shop" : null), classList: { contains: () => false } });
  assert.equal(ticks, 1);
});

const SUPPORT_CIRCLE = 'class="head-btn" data-action="goto" data-view="support"';

test("the home header carries a support circle with the unread count only when support is open", async () => {
  const customer = (badges) => ({ ...me("user").customer, badges });
  let env = await boot(me("user", { customer: customer({ support: 2 }) }));
  let html = env.element("root").innerHTML;
  assert.ok(html.includes(SUPPORT_CIRCLE), "support circle in the header");
  assert.ok(html.includes('<span class="head-count" aria-hidden="true">۲</span>'), "unread count on the circle");
  env = await boot(me("user", { customer: customer({ support: 250 }) }));
  assert.ok(env.element("root").innerHTML.includes('class="head-count" aria-hidden="true">۹۹+<'), "large counts are capped");
  env = await boot(me("user", { customer: customer({ support: 0 }) }));
  html = env.element("root").innerHTML;
  assert.ok(html.includes(SUPPORT_CIRCLE) && !html.includes("head-count"), "no count when nothing is waiting");
  env = await boot(me("user", { sections: ["services", "shop"], shop: { name: "s" } }), { pathname: `/miniapp/s/${KEY}/` });
  assert.ok(!env.element("root").innerHTML.includes(SUPPORT_CIRCLE), "no circle when the shop has support closed");
});

test("the header shows the shop's own caption over its name, and nothing in its place when there is none", async () => {
  let env = await boot(me("user", { brand: { name: "Nova", tagline: "VPN پرسرعت", logo_url: "", accent: "", notice: "" } }));
  assert.ok(env.element("root").innerHTML.includes('<span class="muted sm">VPN پرسرعت</span><h1><bdi>Nova</bdi></h1>'));
  env = await boot(me("user", { brand: { name: "Nova", tagline: "  ", logo_url: "", accent: "", notice: "" } }));
  assert.ok(env.element("root").innerHTML.includes('<div class="head-title"><h1><bdi>Nova</bdi></h1></div>'));
});

test("the account shows the balance with its unit and says when wallet payments are off", async () => {
  const account = async (body) => {
    const env = await boot(body);
    env.mini.app.go("account");
    await settle();
    return env.element("root").innerHTML;
  };
  let html = await account(me("user"));
  assert.ok(html.includes("<bdi>۱٬۰۰۰</bdi>\u00a0<small>تومان</small>"), "Persian digits, «٬» and the unit apart");
  assert.ok(!html.includes("پرداخت با کیف پول خاموش است"), "the usual state is not written");
  const customer = { ...me("user").customer, wallet_pay_enabled: false };
  html = await account(me("user", { customer }));
  assert.ok(html.includes("پرداخت با کیف پول خاموش است"));
});

test("with loyalty on, the points card leads to the club", async () => {
  const customer = { ...me("user").customer, loyalty_enabled: true, points: 1500 };
  const html = (await boot(me("user", { customer }))).element("root").innerHTML;
  assert.match(html, /<button[^>]*data-action="goto" data-view="club">[^]*?امتیاز[^]*?۱٬۵۰۰/);
});

test("an on-hold service says that its time starts with the first connection", async () => {
  const R = (await boot(me("user"))).mini.render;
  const base = { id: 1, username: "s", status: "on_hold", traffic: "0 بایت از نامحدود", subscription_url: "" };
  let html = R.serviceDetailHtml({ ...base, pending_start: true }, { walletPay: false, qr: false });
  assert.ok(html.includes("شروع نشده") && html.includes("از اولین اتصال") && !html.includes("بدون پایان"));
  html = R.serviceDetailHtml({ ...base, status: "expired", expire_days: 0 }, { walletPay: false, qr: false });
  assert.ok(html.includes("تمام شده") && !html.includes("از اولین اتصال"));
});

const GLANCES = [1, 2, 3, 4, 5, 6].map((id) => ({ id, username: `u${id}`, status: "active", days_left: id * 5, plan_name: "ماهانه", plan_days: 30 }));

test("home opens on the primary service and lists three others, those that need attention first", async () => {
  const home = { service_count: 6, primary: GLANCES[0], attention: [GLANCES[1]], recent: [GLANCES[0], GLANCES[4], GLANCES[5]] };
  const html = (await boot(me("user", { customer: { ...me("user").customer, home } }))).element("root").innerHTML;
  assert.ok(html.includes('class="service-open" data-action="open-service" data-id="1"'));
  const rows = [...html.matchAll(/class="list-row[^"]*" data-action="open-service" data-id="(\d+)"/g)].map((m) => m[1]);
  assert.deepEqual(rows, ["2", "5", "6"]);
  assert.match(html, /data-view="services"[^>]*>[^<]*همهٔ ۶ سرویس/);
});

test("the home card shows the stored time at once and keeps it when the panel does not answer", async () => {
  const home = { service_count: 1, primary: { ...GLANCES[1], id: 9 }, attention: [], recent: [] };
  // The panel read of this service answers 404 here.
  const html = (await boot(me("user", { customer: { ...me("user").customer, home } }))).element("root").innerHTML;
  assert.ok(html.includes('stroke-dasharray="33 100"') && html.includes("۱۰") && html.includes('data-action="refresh-service"'));
});

test("the account says since when", async () => {
  for (const role of ["user", "reseller"]) {
    const env = await boot(me(role, { nav: NAV.user, user: { id: 1, name: "a", role, joined_at: "2026-12-01T10:00:00Z" } }));
    env.mini.app.go("account");
    await settle();
    assert.match(env.element("root").innerHTML, /عضو از[^]*۱۴۰۵\/۰۹\/۱۰/);
  }
});

(async () => {
  for (const [name, fn] of tests) {
    try { await fn(); } catch (err) { console.error("FAILED:", name); throw err; }
  }
  console.log(`Mini App brand: ${tests.length} checks passed`);
})().catch((err) => { console.error(err); process.exitCode = 1; });
