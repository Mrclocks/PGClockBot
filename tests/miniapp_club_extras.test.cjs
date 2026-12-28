"use strict";
// Mini App wheel, cashback and server status: escaped text, one spin per tap, hidden empty cards, keyset paging.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle } = require("./miniapp_env.cjs");

const HOSTILE = "<img src=x onerror=alert(1)>";

function me(brand) {
  return {
    persona: "user", commerce_allowed: true, currency: "تومان", panel_base: "", brand: brand || null,
    nav: [{ id: "home", label: "خانه", icon: "home" }, { id: "account", label: "حساب", icon: "account" }],
    user: { id: 1, name: "a" },
    customer: { wallet: 0, wallet_pay_enabled: true, qr_enabled: true, commerce_allowed: true, home: { service_count: 0, attention: [], recent: [] } },
  };
}

const CLUB = { club: {
  enabled: true, points: 300, tier: null, month_points: 0,
  referral: { code: "R", link: "https://t.me/ClockBot?start=ref_R", invited: 0, earned_points: 0 },
  rewards: [], services: [], discounts: [], history: [], history_more: false,
} };

function wheel(over) {
  return { wheel: { enabled: true, can_spin: true, block_reason: "", spin_cost: 10, free_spins_left: 0, points: 300,
    spins_today: 1, daily_limit: 3, ...(over || {}) }, prizes: [HOSTILE, "۵ گیگ"] };
}

function router(s) {
  return async (method, url, body) => {
    s.calls.push([method, url, body]);
    for (const [pattern, handler] of s.overrides || []) if (pattern.test(method + " " + url)) return handler(body, url);
    if (url === "/api/mini/me") return { status: 200, body: me(s.brand) };
    if (url === "/api/mini/club") return { status: 200, body: CLUB };
    if (url === "/api/mini/club/wheel") return { status: 200, body: s.wheel || wheel() };
    if (url === "/api/mini/cashback") return { status: 200, body: s.cashback || { enabled: false, offers: [], pending: [], pending_total: 0 } };
    if (url === "/api/mini/support") return { status: 200, body: { faq: [], tickets: [] } };
    if (url.startsWith("/api/mini/connection-status")) return s.servers(url);
    if (url.startsWith("/api/mini/activity")) return { status: 200, body: { items: [] } };
    if (url === "/api/mini/topup") return { status: 200, body: { recent: [] } };
    return { status: 404, body: { detail: "پیدا نشد" } };
  };
}

async function boot(extra) {
  const s = { calls: [], servers: () => ({ status: 200, body: { servers: [], next_after: null } }), ...(extra || {}) };
  const env = loadMiniApp({ routes: router(s) });
  env.context.Telegram.WebApp.openTelegramLink = (url) => env.calls.push({ method: "TG_LINK", url });
  env.mini.app.start();
  await settle();
  return { env, s };
}

async function open(env, view) {
  env.mini.app.go(view);
  await settle();
  return env.element("root").innerHTML;
}

const spins = (s) => s.calls.filter(([m, u]) => m === "POST" && u === "/api/mini/club/wheel/spin");

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("the wheel card escapes prize names and offers one spin button", async () => {
  const { env } = await boot();
  const html = await open(env, "club");
  assert.ok(html.includes("گردونه شانس") && html.includes("&lt;img") && !html.includes("<img src=x"));
  assert.equal(html.split('data-action="wheel-spin"').length - 1, 1);
  assert.ok(html.includes("هر چرخش ۱۰ امتیاز"));
  assert.ok(!html.includes("چرخش رایگان امروز را زده‌اید"), "nothing is said of an allowance the shop does not give");
});

test("a closed wheel is not drawn and a blocked one says why without a button", async () => {
  let { env } = await boot({ wheel: wheel({ enabled: false }) });
  assert.ok(!(await open(env, "club")).includes("چرخ شانس"));
  ({ env } = await boot({ wheel: wheel({ can_spin: false, block_reason: HOSTILE }) }));
  const html = await open(env, "club");
  assert.ok(!html.includes('data-action="wheel-spin"') && html.includes("&lt;img"));
});

test("a double tap spins once and the result sheet shows the escaped prize", async () => {
  let release;
  const gate = new Promise((done) => { release = done; });
  const result = { prize_label: HOSTILE, prize_type: "points", type_label: "امتیاز", prize_value: 20, won: true,
    used_free_spin: false, cost_points: 10, discount_code: "", replayed: false };
  const { env, s } = await boot({ overrides: [[/POST \/api\/mini\/club\/wheel\/spin/, async () => { await gate;
    return { status: 200, body: { result, wheel: wheel({ can_spin: false, block_reason: "سقف امروز پر شد" }).wheel } }; }]] });
  await open(env, "club");
  const button = trigger({});
  env.mini.app.ACTIONS["wheel-spin"](button);
  env.mini.app.ACTIONS["wheel-spin"](button);
  release();
  await settle();
  assert.equal(spins(s).length, 1);
  const sheet = env.element("sheet-body").innerHTML;
  assert.ok(sheet.includes("&lt;img") && !sheet.includes("<img src=x") && sheet.includes("هزینه: ۱۰ امتیاز"));
  assert.ok(env.element("root").innerHTML.includes("سقف امروز پر شد"), "the club shows the wheel the server returned");
});

test("a refused spin shows the server's message and reads the wheel again", async () => {
  const { env, s } = await boot({ overrides: [[/POST \/api\/mini\/club\/wheel\/spin/, () => ({ status: 400, body: { detail: "امتیاز کافی نیست" } })]] });
  await open(env, "club");
  const before = s.calls.filter(([, u]) => u === "/api/mini/club/wheel").length;
  env.mini.app.ACTIONS["wheel-spin"](trigger({}));
  await settle();
  assert.ok(env.toasts.some((t) => t.textContent.includes("امتیاز کافی نیست")));
  assert.ok(s.calls.filter(([, u]) => u === "/api/mini/club/wheel").length > before);
});

test("the wheel is drawn from its segments, labels escaped, and the prize list gives way to it", async () => {
  const segments = [{ id: 7, label: HOSTILE, empty: false }, { id: 8, label: "پوچ", empty: true }, { id: 9, label: "۵ گیگ", empty: false }];
  const { env } = await boot({ wheel: { ...wheel(), segments } });
  const html = await open(env, "club");
  assert.ok(html.includes("data-wheel-disc") && html.includes("wheel-pointer"));
  assert.equal(html.split('class="wheel-seg').length - 1, 3);
  assert.equal(html.split('class="wheel-label is-empty"').length - 1, 1, "only the empty prize's label is muted");
  assert.ok(!html.includes("<img src=x") && html.includes("&lt;img"));
  assert.ok(!html.includes('class="prize-list"'));
});

function seg(id, label, empty) {
  return { id, label, empty: !!empty };
}

test("the hub is the only spin control of a drawn wheel, and a blocked wheel's hub is disabled", async () => {
  const segments = [seg(1, "۵ گیگ"), seg(2, "پوچ", true)];
  const { env } = await boot();
  const R = env.context.PGMini.render;
  const ready = R.wheelCardHtml({ ...wheel(), segments });
  assert.equal(ready.split('data-action="wheel-spin"').length - 1, 1);
  assert.ok(/<button[^>]*class="wheel-hub is-ready"[^>]*data-action="wheel-spin"[^>]*aria-label=/.test(ready));
  assert.ok(!ready.includes('class="btn ghost block" data-action="wheel-spin"'), "no second spin button under a drawn wheel");
  const blocked = R.wheelCardHtml({ ...wheel({ can_spin: false, block_reason: HOSTILE }), segments });
  assert.ok(/<button[^>]*class="wheel-hub"[^>]*disabled/.test(blocked) && !blocked.includes('data-action="wheel-spin"'));
  assert.ok(blocked.includes('class="badge is-warn"') && blocked.includes("&lt;img") && !blocked.includes("<img src=x"));
});

test("neighbouring prizes never share a colour, round the wheel included", async () => {
  const { env } = await boot();
  const R = env.context.PGMini.render;
  for (let count = 2; count <= 16; count += 1) {
    const segments = Array.from({ length: count }, (_, i) => seg(i + 1, `جایزه ${i}`));
    const tones = [...R.wheelCardHtml({ ...wheel(), segments }).matchAll(/class="wheel-seg tone-([a-z0-9]+)"/g)].map((m) => m[1]);
    assert.equal(tones.length, count);
    tones.forEach((tone, i) => assert.notEqual(tone, tones[(i + 1) % count], `count=${count} at ${i}`));
  }
});

test("a long prize name gets smaller type, never larger than a short one's, and is cut with an ellipsis", async () => {
  const { env } = await boot();
  const R = env.context.PGMini.render;
  const sizes = (label) => [...R.wheelCardHtml({ ...wheel(), segments: [seg(1, label), seg(2, "پوچ", true)] })
    .matchAll(/font-size="([0-9.]+)"/g)].map((m) => Number(m[1]));
  const [short] = sizes("۵ گیگ");
  const [long] = sizes("۲۰ هزار تومان اعتبار");
  assert.ok(long < short && long >= 6 && short <= 9.5, `${long} < ${short}`);
  assert.ok(R.wheelCardHtml({ ...wheel(), segments: [seg(1, "۲۰ هزار تومان اعتبار کیف پول")] }).includes("…"));
});

test("the prize a spin landed on stays lit on the redrawn wheel", async () => {
  const { env } = await boot();
  const R = env.context.PGMini.render;
  const segments = [seg(1, "۵ گیگ"), seg(2, "پوچ", true), seg(3, "۱۰٪")];
  assert.ok(!R.wheelCardHtml({ ...wheel(), segments }).includes("wheel-win"));
  const lit = R.wheelCardHtml({ ...wheel(), segments, last_prize_id: 3 });
  assert.equal(lit.split('class="wheel-win"').length - 1, 1);
  assert.ok(/tone-[a-z0-9]+" d="[^"]+"\/><path class="wheel-win"[^>]*\/><text[^>]*>۱۰٪</.test(lit), "the light sits on the prize that won");
});

test("a spin lights the prize it landed on for the length of its glow, then the wheel is plain again", async () => {
  const segments = [seg(1, "۵ گیگ"), seg(2, "پوچ", true), seg(3, "۱۰٪")];
  const result = { prize_id: 3, prize_label: "۱۰٪", won: true, used_free_spin: false, cost_points: 10 };
  const { env } = await boot({ wheel: { ...wheel(), segments }, overrides: [[/POST \/api\/mini\/club\/wheel\/spin/, () => (
    { status: 200, body: { result, wheel: wheel().wheel } })]] });
  // Hold back the glow's timer (the only long one) so the wheel can be read while it glows; others run at once.
  const later = [];
  const runNow = env.context.setTimeout;
  env.context.setTimeout = (fn, ms) => (Number(ms) >= 2000 ? later.push(fn) : runNow(fn, ms));
  await open(env, "club");
  env.mini.app.ACTIONS["wheel-spin"](trigger({}));
  await settle();
  assert.ok((await open(env, "club")).includes('class="wheel-win"'), "the landed prize stays lit while it glows");
  assert.equal(later.length, 1, "one timer ends the glow");
  later.forEach((fn) => fn());
  const html = await open(env, "club");
  assert.ok(html.includes("data-wheel-disc") && !html.includes("wheel-win"), "nothing stays lit after the glow");
  assert.ok(!html.includes("is-spinning"));
});

test("without segments the card keeps the prize list and draws no wheel", async () => {
  const { env } = await boot();
  const html = await open(env, "club");
  assert.ok(html.includes('class="prize-list"') && !html.includes("data-wheel-disc"));
});

test("a wallet floor shows what is needed and what the customer has", async () => {
  const { env } = await boot({ wheel: wheel({ can_spin: false, block_reason: "موجودی کافی نیست", min_wallet: 40000, wallet: 1500 }) });
  const html = await open(env, "club");
  const R = env.context.PGMini.core;
  assert.ok(html.includes(`حداقل موجودی ${R.money(40000)}`) && html.includes(`موجودی شما ${R.money(1500)}`));
  assert.ok(!html.includes('data-action="wheel-spin"'));
});

test("the turn always lands the chosen segment under the pointer, past several whole turns", async () => {
  const { env } = await boot();
  const R = env.context.PGMini.render;
  for (const count of [1, 2, 3, 8, 10, 16]) {
    for (let index = 0; index < count; index += 1) {
      for (const offset of [-1, 0, 1]) {
        const current = 137;
        const turn = R.wheelTurnFor(index, count, current, offset);
        assert.ok(turn - current >= 5 * 360 - 360, "it spins several turns");
        const step = 360 / count;
        // The pointer sits at 0°: the segment's angle after the turn must contain it.
        const under = ((360 - (turn % 360)) % 360 + 360) % 360;
        assert.ok(under >= index * step && under < (index + 1) * step, `count=${count} index=${index} offset=${offset}`);
      }
    }
  }
});

test("cashback is hidden when empty and lists escaped offers and the pending total", async () => {
  let { env } = await boot();
  assert.ok(!(await open(env, "account")).includes("کش‌بک"));
  ({ env } = await boot({ cashback: { enabled: true, pending_total: 150,
    offers: [{ name: HOSTILE, percent: 12.5, fixed_amount: null, max_per_order: 5000, min_order_amount: 0, events: ["خرید"],
      first_purchase_only: true, ends_at: null }],
    pending: [{ amount: 150, available_at: null, label: HOSTILE }] } }));
  const html = await open(env, "account");
  assert.ok(html.includes("کش‌بک") && html.includes("کش‌بک برای خرید"));
  assert.ok(html.includes("&lt;img") && !html.includes("<img src=x"));
  assert.ok(html.includes("فقط اولین خرید") && html.includes("در راه کیف پول شما"));
});

test("a cashback rule that gives volume or days reads as a gift, escaped", async () => {
  const { env } = await boot({ cashback: { enabled: true, pending_total: 0, pending: [],
    offers: [{ name: "حجم", percent: null, fixed_amount: null, max_per_order: null, min_order_amount: 0, events: ["تمدید"],
      first_purchase_only: false, ends_at: null, gift: "5 گیگابایت " + HOSTILE }] } });
  const html = await open(env, "account");
  assert.ok(html.includes("۵ گیگابایت") && html.includes("هدیه برای تمدید"));
  assert.ok(!html.includes("کش‌بک برای تمدید"), "a gift offer is not shown as money");
  assert.ok(html.includes("&lt;img") && !html.includes("<img src=x"));
});

test("support links to the server status, which pages with its cursor and escapes names", async () => {
  const { env, s } = await boot({ servers: (url) => url.includes("after=")
    ? { status: 200, body: { servers: [{ name: "هلند", status: "down", label: "قطع", checked_at: null, stale: true }], next_after: null } }
    : { status: 200, body: { servers: [{ name: HOSTILE, status: "healthy", label: "در دسترس", checked_at: null, stale: false }], next_after: 41 } } });
  assert.ok((await open(env, "support")).includes('data-view="servers"'));
  let html = await open(env, "servers");
  assert.ok(html.includes("&lt;img") && !html.includes("<img src=x") && html.includes('data-action="servers-more"'));
  env.mini.app.ACTIONS["servers-more"]();
  env.mini.app.ACTIONS["servers-more"]();
  await settle();
  html = env.element("root").innerHTML;
  assert.ok(html.includes("هلند") && html.includes("ممکن است قدیمی باشد") && !html.includes('data-action="servers-more"'));
  assert.deepEqual(s.calls.filter(([, u]) => u.startsWith("/api/mini/connection-status")).map(([, u]) => u),
    ["/api/mini/connection-status", "/api/mini/connection-status?after=41"]);
});

test("no published servers reads as an empty state, and a failure offers a retry", async () => {
  let { env } = await boot();
  assert.ok((await open(env, "servers")).includes("هنوز منتشر نشده"));
  ({ env } = await boot({ servers: () => ({ status: 503, body: { detail: "در دسترس نیست" } }) }));
  assert.ok((await open(env, "servers")).includes('data-action="retry"'));
});

test("the invite message names the shop as plain text", async () => {
  const { env } = await boot({ brand: { name: "فروشگاه & <b>" } });
  await open(env, "club");
  env.mini.app.ACTIONS["share-invite"]();
  const [url] = env.calls.filter((c) => c.method === "TG_LINK").map((c) => new URL(c.url));
  assert.equal(url.searchParams.get("url"), "https://t.me/ClockBot?start=ref_R");
  assert.ok(url.searchParams.get("text").startsWith("من از «فروشگاه & <b>» سرویس می‌گیرم."));
  assert.equal([...url.searchParams.keys()].join(","), "url,text");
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
  console.log(`Mini App club extras: ${tests.length} checks passed`);
})().catch((err) => { console.error(err); process.exit(1); });
