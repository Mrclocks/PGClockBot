"use strict";
// «فروشگاه», representatives and shortcuts of the staff's Mini App: what is escaped, what is asked before a change, and
// what each window sends.
const assert = require("node:assert/strict");
const { loadMiniApp, trigger, settle, STAFF_NAV, staffDesk } = require("./miniapp_env.cjs");

const HOSTILE = '<img src=x onerror="1">';
const PLAN = { id: 3, name: HOSTILE, price: 1000, days: 30, gigabytes: 10, sort: 1, on: true, is_trial: false, category: HOSTILE };
const CHILD = {
  id: 9, name: HOSTILE, username: HOSTILE, gigabytes: 10, users: 0, sold: 2, unsold: 8, is_payg: false, state: "", tone: "", refusal: HOSTILE,
  ends_at: null, is_on: true, in_family: true, has_telegram: false, days: null, earlier_note: "", off_effect: "بسته می‌شود.", remove_effect: HOSTILE,
  fixed: 10, period: 0, plan: HOSTILE, has_period: false, generation: 4, renew_effect: "دورهٔ تازه.",
  plans: [{ id: 21, label: HOSTILE, gigabytes: 20, days: 30, amount: null }, { id: 22, label: "طلایی", gigabytes: 50, days: 0, amount: null }],
  note: "", room: { gb: 40, users: 5 }, offer: null, groups: [{ id: 1, label: HOSTILE, on: true }, { id: 2, label: "B", on: false }],
  permissions: [{ title: HOSTILE, items: [{ id: "plans", label: HOSTILE, on: true }, { id: "orders", label: "سفارش", on: false }] }],
};
const CHILD_REQUEST = { id: 31, name: HOSTILE, handle: "@a", plan: HOSTILE, renewal: false, gigabytes: 20, users: 0, days: 30, price: 5000, username: HOSTILE,
  state: "منتظر تأیید", problem: HOSTILE, cost: 700, created_at: null, can_approve: true, can_reject: true };
const CHILD_PLAN = { id: 21, name: HOSTILE, description: HOSTILE, gigabytes: 20, users: 0, days: 30, price: 1000, on: true, category_id: 7, category: HOSTILE, holders: 0, sort: 4 };
const PAGES = {
  store: { counts: { plans: 1, child_plans: 0, discounts: 0, gifts: 1 }, broadcast: true, nodes: true, switches: [
    { code: "mt", label: "حالت تعمیرات", on: false, group: "shop", ask: "بسته شود؟" }, { code: "tr", label: HOSTILE, on: true, group: "payment", ask: "" }] },
  plans: { items: [PLAN, { ...PLAN, id: 4, is_trial: true, category: "" }] },
  "gift-codes": { items: [{ id: 5, code: HOSTILE, kind: "wallet", amount: 500, percent: 0, used: 0, note: HOSTILE, on: true, state: "" }] },
  discounts: { items: [{ id: 6, title: HOSTILE, kind: "percent", value: 10, scope: HOSTILE, on: true, state: "", ends_at: null }],
    scopes: [{ id: "plan", label: "یک پلن" }, { id: "fixed", label: "پلن‌های ثابت" }], plans: [{ id: 3, label: HOSTILE }], categories: [] },
  broadcasts: { items: [{ id: 7, text: HOSTILE, audience: HOSTILE, status: "در صف", tone: "", active: true, total: 2, sent: 0, failed: 0 }], closed: "",
    segments: [{ id: "all", label: "همه", hint: "همهٔ کاربران", days: 0, group: "همه" }, { id: "users", label: "مشتریان", hint: HOSTILE, days: 3, group: "همه" }] },
  nodes: { items: [{ id: 8, name: HOSTILE, address: "a.example.com", core: "", state: "قطع", tone: "danger", kind: "err" }], down: 1, waiting: 0, total: 1 },
  children: { items: [{ id: 9, name: HOSTILE, username: "ali", gigabytes: 10, users: 0, sold: 2, is_payg: false, state: "", tone: "", refusal: HOSTILE }], total: 1, page: 1, has_more: false, closed: "", limit: 0, made: 1 },
  "children/9": CHILD,
  "children/new": { room: { gb: 40, users: null }, offer: null, groups: CHILD.groups, note: "", plans: CHILD.plans },
  "child-plans": { items: [CHILD_PLAN, { ...CHILD_PLAN, id: 22, on: false, holders: 2, category_id: 0, category: "" }] },
  "child-requests": { items: [CHILD_REQUEST, { ...CHILD_REQUEST, id: 32, can_approve: false, price: 0, cost: 0 }], total: 45, page: 1, pages: 3 },
  "child-sales": { on: true, auto: false, warn: 3, terms: HOSTILE, terms_on: true, terms_button: HOSTILE, terms_again: false, button_max: 64, warn_choices: [{ id: 3, label: "۳ روز" }, { id: 7, label: "۷ روز" }], terms_max: 3000, note: "" },
  "child-plans/21": { item: CHILD_PLAN, categories: [{ id: 7, label: HOSTILE }], note: "", groups: CHILD.groups, permissions: CHILD.permissions },
  "child-plans/new": { item: null, categories: [], note: "گروه‌ها پیدا نشد", groups: [], permissions: [] },
  resellers: { items: [{ id: 10, name: HOSTILE, tags: [], plan: HOSTILE, customers: null, sales: 5, state: "مسدود" }], total: 1, page: 1, has_more: false, sort: "s", sorts: [{ id: "s", label: "فروش" }] },
  "resellers/10": { id: 10, name: HOSTILE, tags: [], plan: HOSTILE, customers: 1, sales: 5, wallet: 0, is_payg: false, has_package: true, gigabytes: 0, users: 0, state: "مسدود", bot: "", pg_username: HOSTILE },
  shortcuts: { limit: 2, default_keys: ["user"], chosen: [{ id: "plan", label: "پلن‌ها", path: "", place: 1 }], others: [{ id: "user", label: HOSTILE, path: "", place: 0 }, { id: "backup", label: "بکاپ", path: "/backup", place: 2 }] },
};

function me() {
  return { persona: "admin", name: "A", currency: "تومان", shop: null, sections: [], theme: { accent: "", accent_fg: "" }, nav: STAFF_NAV,
    customer: { wallet: 0, wallet_pay_enabled: false, qr_enabled: false, commerce_allowed: false, home: { service_count: 0, attention: [], recent: [] } } };
}

async function boot({ pages = {}, confirm = true, count = 12, login, onPost } = {}) {
  const calls = [];
  const asked = [];
  const answers = { ...PAGES, ...pages };
  const env = loadMiniApp({ routes: async (method, url, body) => {
    calls.push([method, url, body]);
    if (url === "/api/mini/me") return { status: 200, body: me() };
    if (url === "/api/mini/ops") {
      const desk = staffDesk();
      return { status: 200, body: { stats: {}, can_review: false, can_tickets: false, ...desk, rights: { ...desk.rights, resellers: true }, has_children: true,
        shortcuts: [{ id: "plan", label: HOSTILE, path: "" }, { id: "receipts", label: "رسیدها", path: "" }, { id: "unknown", label: "x", path: "" }] } };
    }
    if (method === "POST" && onPost) return onPost(url, body);
    if (method === "POST") return { status: 200, body: { changed: true, login } };
    if (url.includes("broadcasts/audience")) return { status: 200, body: { count } };
    const name = url.replace("/api/mini/staff/", "").split("?")[0];
    return answers[name] ? { status: 200, body: answers[name] } : { status: 502, body: { detail: "پاسخ نداد" } };
  } });
  env.context.Telegram.WebApp.showConfirm = (message, done) => { asked.push(message); done(confirm); };
  env.mini.app.start();
  await settle();
  const act = async (name, attrs = {}) => {
    env.mini.app.ACTIONS[name](trigger(attrs));
    await settle();
  };
  const open = async (view) => {
    env.mini.app.go(view);
    await settle();
    return env.element("root").innerHTML;
  };
  return { env, calls, asked, act, open, sheet: () => env.element("sheet-body").innerHTML, posts: () => calls.filter(([method]) => method === "POST") };
}

const type = (env, name, value) => env.dispatch("input", { ...trigger({ "data-input": "staff-form" }), name, value });
async function submit(env, name) {
  const button = trigger({});
  env.mini.app.submitForm({ getAttribute: (key) => (key === "data-form" ? name : null), querySelector: () => button, elements: {} });
  await settle();
}
const isSafe = (html) => html.includes("&lt;img") && !html.includes("<img src=x");

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("everything written by people is escaped on every page and in every window", async () => {
  const { act, open, sheet } = await boot();
  for (const [view, windows] of Object.entries({
    settings: [], plans: [["staff-plan", 3], ["staff-plan-edit", 3]], gifts: [["staff-code", 5]], discounts: [["staff-discount", 6]],
    broadcasts: [["staff-broadcast", 7]], nodes: [],
  })) {
    assert.ok(isSafe(await open(view)), view);
    for (const [name, id] of windows) {
      await act(name, { "data-id": id });
      assert.ok(isSafe(sheet()), name);
    }
  }
  await act("staff-discount-new");
  await act("staff-discount-target");
  assert.ok(isSafe(sheet()), "targets");
  await act("staff-shortcuts");
  assert.ok(isSafe(sheet()), "shortcuts");
});

test("representatives and sub-representatives are lists of «مشتری‌ها» with safe cards", async () => {
  const { env, act, sheet } = await boot();
  for (const [tab, name, id] of [["resellers", "staff-reseller", 10], ["children", "staff-child", 9]]) {
    await act("customers-tab", { "data-tab": tab });
    assert.ok(isSafe(env.element("root").innerHTML), tab);
    await act(name, { "data-id": id });
    assert.ok(isSafe(sheet()), name);
    env.mini.app.closeSheet();
  }
});

const LOGIN = { username: HOSTILE, password: "p<w", web_url: "https://a.example.com", pg_url: "", telegram_url: "https://t.me/b?start=1", minutes: 15, note: HOSTILE };

test("every window of a sub-representative is safe", async () => {
  const { act, sheet, open } = await boot();
  await open("customers");
  await act("customers-tab", { "data-tab": "children" });
  for (const name of ["renew", "groups", "perms", "remove"]) {
    await act("staff-child", { "data-id": 9 });
    await act(`staff-child-${name}`, { "data-id": 9 });
    assert.ok(isSafe(sheet()), name);
  }
  await act("staff-child-new");
  assert.ok(isSafe(sheet()), "new");
});

test("the packages for sub-representatives are safe in every window", async () => {
  const { act, sheet } = await boot();
  await act("staff-child-plans");
  assert.ok(isSafe(sheet()) && sheet().includes("خاموش"), "list");
  await act("staff-child-plan", { "data-id": 21 });
  assert.ok(isSafe(sheet()), "card");
  await act("staff-child-plan-edit", { "data-id": 21 });
  assert.ok(isSafe(sheet()), "form");
});

test("requests are safe, approved for the shown cost and rejected only after a question", async () => {
  for (const confirm of [false, true]) {
    const { act, sheet, asked, posts } = await boot({ confirm });
    await act("staff-child-requests");
    assert.ok(isSafe(sheet()) && sheet().includes("staff-child-requests-page"), "list");
    await act("staff-child-request", { "data-id": 31 });
    assert.ok(isSafe(sheet()), "card");
    await act("staff-child-request-approve", { "data-id": 31 });
    await act("staff-child-requests");
    await act("staff-child-request-reject", { "data-id": 31 });
    assert.equal(asked.length, 2);
    assert.deepEqual(posts().map(([, url, body]) => [url.replace("/api/mini/staff/child-requests/", ""), JSON.stringify(body)]),
      confirm ? [["31/approve", '{"expected_amount":700}'], ["31/reject", "{}"]] : []);
    await act("staff-child-requests");
    await act("staff-child-request", { "data-id": 32 });
    assert.ok(!sheet().includes("staff-child-request-approve"), "an unpaid one cannot be approved");
  }
});

test("the settings for selling are kept while a choice is made and sent together", async () => {
  const { env, act, sheet, posts } = await boot();
  await act("staff-child-sales");
  assert.ok(isSafe(sheet()), "form");
  type(env, "terms", "قانون");
  type(env, "terms_button", "قبول");
  await act("staff-child-sales-warn", { "data-id": 7 });
  assert.ok(sheet().includes("قانون"));
  await submit(env, "staff-child-sales");
  assert.deepEqual(posts().map(([, , body]) => JSON.stringify(body)), ['{"on":true,"auto":false,"warn":7,"terms":"قانون","terms_on":true,"terms_button":"قبول","terms_again":false}']);
});

test("a package somebody holds has no remove button", async () => {
  const { act, sheet } = await boot();
  for (const [id, removable] of [[21, true], [22, false]]) {
    await act("staff-child-plans");
    await act("staff-child-plan", { "data-id": id });
    assert.equal(sheet().includes("staff-child-plan-remove"), removable, String(id));
  }
});

test("a package is saved whole, and what the window could not show is left out", async () => {
  const { env, act, posts } = await boot();
  await act("staff-child-plans");
  await act("staff-child-plan-edit", { "data-id": 21 });
  type(env, "name", "نقره‌ای");
  type(env, "users", "۵");
  await act("staff-child-plan-category", { "data-id": 0 });
  await submit(env, "staff-child-plan");
  await act("staff-child-plan-new");
  type(env, "name", "تازه");
  type(env, "days", "");
  await submit(env, "staff-child-plan");
  assert.equal(posts().length, 1, "no volume, nothing is sent");
  type(env, "gb", "12");
  await submit(env, "staff-child-plan");
  assert.deepEqual(posts().map(([, url, body]) => [url.replace("/api/mini/staff/", ""), JSON.stringify(body)]), [
    ["child-plans/21", JSON.stringify({ name: "نقره‌ای", description: HOSTILE, price: 1000, gb: 20, users: 5, days: 30, sort: 4, category: 0, groups: [1], permissions: ["plans"] })],
    ["child-plans", '{"name":"تازه","description":"","price":0,"gb":12,"users":0,"days":0,"sort":0,"category":0}'],
  ]);
});

test("switching and removing a package ask first", async () => {
  for (const confirm of [false, true]) {
    const { act, posts, asked } = await boot({ confirm });
    await act("staff-child-plans");
    await act("staff-child-plan-switch", { "data-id": 21 });
    await act("staff-child-plans");
    await act("staff-child-plan-remove", { "data-id": 21 });
    assert.equal(asked.length, 2);
    assert.deepEqual(posts().map(([, url]) => url.replace("/api/mini/staff/child-plans/", "")), confirm ? ["21/switch", "21/delete"] : []);
  }
});

test("a renewal sends the chosen package, the renewal it was opened for and the price shown", async () => {
  const plans = CHILD.plans.map((plan) => ({ ...plan, amount: plan.id * 1000 }));
  for (const [pages, body, questions] of [
    [{}, { plan: 22, generation: 4 }, 0],
    [{ "children/9": { ...CHILD, plans } }, { plan: 22, generation: 4, expected_amount: 22000 }, 1],
  ]) {
    const { env, act, posts, asked } = await boot({ pages });
    await act("staff-child", { "data-id": 9 });
    await act("staff-child-renew", { "data-id": 9 });
    await act("staff-child-pick-plan", { "data-id": 22 });
    await submit(env, "staff-child-renew");
    assert.deepEqual([JSON.stringify(posts()[0][2]), asked.length], [JSON.stringify(body), questions]);
  }
});

test("the volume of one period is sent beside the fixed one, only where it can be given", async () => {
  const { env, act, posts } = await boot({ pages: { "children/9": { ...CHILD, has_period: true, gigabytes: 14, period: 4 } } });
  await act("staff-child", { "data-id": 9 });
  await act("staff-child-share", { "data-id": 9 });
  type(env, "period", "۶");
  await submit(env, "staff-child-share");
  assert.equal(JSON.stringify(posts()[0][2]), '{"gb":10,"users":0,"period_gb":6}');
});

test("a sub-representative made with a package sends the package and nothing typed by hand", async () => {
  const { env, act, posts, sheet } = await boot({ login: LOGIN });
  await act("staff-child-new");
  assert.ok(!sheet().includes('name="gb"'));
  type(env, "username", "shop2");
  await submit(env, "staff-child-new");
  const { key, ...body } = posts()[0][2];
  assert.deepEqual([JSON.stringify(body), key.length], ['{"username":"shop2","plan":21}', 32]);
});

test("each change of a sub-representative sends only its own part", async () => {
  const { env, act, posts, asked } = await boot();
  const change = async (name, fields) => {
    await act("staff-child", { "data-id": 9 });
    await act(`staff-child-${name}`, { "data-id": 9 });
    fields.forEach(([field, value]) => type(env, field, value));
    await submit(env, `staff-child-${name}`);
  };
  await change("share", [["gb", "۲۰"], ["users", ""]]);
  await change("end", [["days", ""]]);
  await change("groups", []);
  await change("perms", []);
  assert.equal(asked.length, 0);
  await change("remove", [["reason", "بسته شد"]]);
  assert.equal(asked.length, 1);
  assert.deepEqual(posts().map(([, url, body]) => [url.replace("/api/mini/staff/children/9/", ""), JSON.stringify(body)]), [
    ["share", '{"gb":20,"users":0}'], ["end", '{"days":null}'], ["groups", '{"groups":[1]}'], ["permissions", '{"permissions":["plans"]}'],
    ["delete", '{"reason":"بسته شد"}'],
  ]);
});

test("volume that costs money names the price first and sends it along", async () => {
  const offer = { price: 1000, spendable: 90000, paid: 10 };
  for (const confirm of [false, true]) {
    const { env, act, posts, asked } = await boot({ confirm, pages: { "children/9": { ...CHILD, room: null, offer } } });
    await act("staff-child", { "data-id": 9 });
    await act("staff-child-share", { "data-id": 9 });
    type(env, "gb", "15");
    await submit(env, "staff-child-share");
    assert.ok(asked[0].includes("۵٬۰۰۰"));
    assert.deepEqual(posts().map(([, , body]) => body.expected_amount), confirm ? [5000] : []);
  }
});

test("a new sub-representative shows its login once, escaped", async () => {
  const { env, act, posts, sheet } = await boot({ login: LOGIN });
  await act("staff-child-new");
  await act("staff-child-pick-plan", { "data-id": 0 });
  type(env, "username", "shop1");
  type(env, "gb", "5");
  await submit(env, "staff-child-new");
  const [, url, body] = posts()[0];
  assert.deepEqual([url, body.username, body.gb, body.groups, body.key.length], ["/api/mini/staff/children", "shop1", 5, [1], 32]);
  assert.ok(isSafe(sheet()) && sheet().includes("p&lt;w"));
});

test("the owner forgives the amount shown and removes a cap, each only after a yes", async () => {
  const report = { balance: 0, time_left: null, bills_usage: true, totals: [], hours: [], top_users: [],
    unbilled: { text: "۸ گیگ", start: 10, end: 18 }, cap: { gb: 5, text: "پر شد", is_cut: true, choices: [] } };
  const pages = { "resellers/10": { ...PAGES["resellers/10"], is_payg: true }, "resellers/10/usage": report };
  for (const confirm of [false, true]) {
    const { act, asked, posts, sheet } = await boot({ pages, confirm });
    await act("staff-reseller", { "data-id": 10 });
    assert.ok(sheet().includes('data-action="staff-reseller-usage"'));
    await act("staff-reseller-usage", { "data-id": 10 });
    await act("staff-forgive");
    await act("staff-cap-off");
    assert.equal(asked.length, 2);
    assert.deepEqual(posts().map(([, url, body]) => [url, JSON.stringify(body)]), confirm
      ? [["/api/mini/staff/resellers/10/forgive", '{"start":10,"end":18}'], ["/api/mini/staff/resellers/10/cap-off", "{}"]] : []);
  }
});

test("a node in trouble is written beside its row, and a silent panel does not hide the settings", async () => {
  assert.ok((await (await boot()).open("settings")).includes("۱ نود خطا"));
  const { open } = await boot({ pages: { nodes: null } });
  const html = await open("settings");
  assert.ok(html.includes('data-view="nodes"') && !html.includes("نود خطا") && html.includes('data-code="mt"'));
  assert.ok((await open("nodes")).includes("پاسخ نداد"));
});

test("the shop and the settings stand as in the panel: its groups, its words and the switches among the settings", async () => {
  const { open } = await boot();
  const store = await open("store");
  const places = ["چیزی که می‌فروشید", "پلن‌ها", "پیام و تخفیف", "پیام گروهی", "تخفیف‌ها", "کد هدیه"].map((words) => store.indexOf(words));
  assert.deepEqual(places, [...places].sort((a, b) => a - b));
  assert.ok(places[0] >= 0 && store.includes("روشن") && !store.includes('data-action="staff-switch"') && !store.includes('data-view="nodes"'));
  assert.ok((await open("settings")).includes('data-action="staff-switch"'));
});

test("a message says how many got it, and why it is not simply done", async () => {
  const at = (extra) => ({ id: 1, text: "سلام", audience: "همه", status: "انجام شد", tone: "", active: false, total: 40, sent: 38, failed: 0, ...extra });
  const later = new Date(Date.now() + 3600e3).toISOString();
  const { open } = await boot({ pages: { broadcasts: { closed: "", segments: [], items: [
    at({ failed: 2 }), at({ active: true, tone: "warn", status: "در صف ارسال" }), at({ active: true, tone: "warn", status: "در صف ارسال", send_after: later }), at({})] } } });
  const html = await open("broadcasts");
  assert.ok(html.includes("۴ پیام") && html.includes("۳۸/۴۰"));
  assert.match(html, /badge is-danger">۲ ناموفق/);
  assert.match(html, /badge is-warn">در صف ارسال/);
  assert.match(html, /badge is-warn">زمان‌بندی‌شده/);
  assert.ok(!html.includes("انجام شد"), "the usual end is not written");
});

test("a sent message can be taken back while its chats are known, after a question that names them", async () => {
  const at = (id, reachable) => ({ id, text: "سلام", audience: "همه", status: "ارسال شد", tone: "", active: false, total: 40, sent: 38, failed: 0, reachable });
  const { open, act, sheet, asked, posts } = await boot({ pages: { broadcasts: { closed: "", segments: [], items: [at(1, 0), at(2, 38)] } } });
  await open("broadcasts");
  await act("staff-broadcast", { "data-id": "1" });
  assert.ok(!sheet().includes("staff-broadcast-take-back"));
  await act("staff-broadcast", { "data-id": "2" });
  assert.ok(sheet().includes("staff-broadcast-take-back"));
  await act("staff-broadcast-take-back", { "data-id": "2" });
  assert.ok(asked[0].includes("۳۸ چت"));
  assert.ok(posts()[0][1].endsWith("broadcasts/2/take-back"));
});

test("a switch that closes something asks first, and says the value it wants", async () => {
  const refused = await boot({ confirm: false });
  await refused.open("settings");
  await refused.act("staff-switch", { "data-code": "mt" });
  assert.deepEqual([refused.asked, refused.posts()], [["بسته شود؟"], []]);
  const { open, act, asked, posts } = await boot();
  await open("settings");
  await act("staff-switch", { "data-code": "tr" });
  assert.equal(asked.length, 0);
  assert.deepEqual(posts().map(([, url, body]) => [url, body.on]), [["/api/mini/staff/store/switches/tr", false]]);
});

test("a plan edit sends only what was changed", async () => {
  const { env, open, act, posts, sheet } = await boot();
  await open("plans");
  await act("staff-plan-edit", { "data-id": 3 });
  await submit(env, "staff-plan");
  type(env, "sort", " ");
  await submit(env, "staff-plan");
  assert.equal(posts().length, 0, "nothing changed, or an empty field");
  type(env, "sort", "1");
  type(env, "price", "۲۰۰۰");
  await submit(env, "staff-plan");
  assert.deepEqual(posts().map(([, url, body]) => [url, { ...body }]), [["/api/mini/staff/plans/3", { price: "۲۰۰۰" }]]);
  await act("staff-plan", { "data-id": 4 });
  assert.ok(!sheet().includes("staff-plan-switch"), "the trial plan has its own switch in the panel");
});

test("a new code and a new discount carry a key and refuse a wrong percent", async () => {
  const { env, open, act, posts, asked } = await boot();
  await open("gifts");
  await act("staff-code-new");
  await act("staff-mode", { "data-tab": "discount" });
  type(env, "percent", "120");
  await submit(env, "staff-code");
  assert.equal(posts().length, 0);
  type(env, "percent", "۲۰");
  await submit(env, "staff-code");
  const [[, url, code]] = posts();
  assert.deepEqual([url, code.kind, code.value, /^[0-9a-f]{32}$/.test(code.key)], ["/api/mini/staff/gift-codes", "discount", "20", true]);

  await act("staff-discount-new");
  type(env, "title", "زمستان");
  type(env, "percent", "10");
  await act("staff-discount-target");
  await act("staff-discount-target-pick", { "data-id": "plan:3" });
  await submit(env, "staff-discount");
  const [, , discount] = posts()[1];
  assert.deepEqual([discount.scope, discount.target, discount.value, discount.notify, discount.title], ["plan", 3, "10", false, "زمستان"]);
  assert.ok(asked.at(-1).includes("۱۰٪"));
});

test("a group message says how many people get it before it is sent", async () => {
  const { env, act, asked, posts } = await boot();
  await act("staff-broadcast-new");
  await act("staff-segment");
  await act("staff-segment-pick", { "data-id": "users" });
  await submit(env, "staff-broadcast");
  assert.equal(posts().length, 0, "a message without words");
  type(env, "text", "سلام");
  await submit(env, "staff-broadcast");
  assert.ok(asked[0].includes("۱۲ نفر"));
  assert.deepEqual([posts()[0][2].segment, posts()[0][2].text], ["users", "سلام"]);
  const empty = await boot({ count: 0 });
  await empty.act("staff-broadcast-new");
  type(empty.env, "text", "سلام");
  await submit(empty.env, "staff-broadcast");
  assert.equal(empty.posts().length, 0, "a group without people");
});

const BROADCAST_PAGE = { items: [], closed: "", segments: [{ id: "all", label: "همه", hint: "همه", days: 0, group: "g" }],
  buttons: [{ id: "shop", label: HOSTILE }, { id: "wallet", label: "کیف پول" }, { id: "faq", label: "سؤالات" }], buttons_max: 2 };

test("a photo goes up only with the message, and its name and the chosen buttons are sent", async () => {
  const { env, act, sheet, posts } = await boot({ pages: { broadcasts: BROADCAST_PAGE },
    onPost: (url) => ({ status: 200, body: url.endsWith("/photo") ? { photo: "a".repeat(32) + ".jpg" } : { changed: true } }) });
  await act("staff-broadcast-new");
  const photo = { name: HOSTILE, type: "image/jpeg", size: 10 };
  env.dispatch("change", { ...trigger({ "data-input": "staff-photo" }), files: [photo] });
  assert.ok(isSafe(sheet()) && sheet().includes('maxlength="1024"'));
  await act("staff-msg-buttons");
  assert.ok(isSafe(sheet()));
  for (const id of ["shop", "wallet", "faq", "shop"]) await act("staff-msg-button", { "data-id": id });
  await act("staff-msg-buttons-done");
  assert.ok(sheet().includes("۱ دکمه"), "two at most, and a second touch takes one off");
  assert.equal(posts().length, 0);
  await submit(env, "staff-broadcast");
  assert.deepEqual(posts().map(([, url]) => url.replace("/api/mini/staff/", "")), ["broadcasts/photo", "broadcasts"]);
  const sent = posts()[1][2];
  assert.deepEqual([sent.text, sent.photo, [...sent.buttons]], ["", "a".repeat(32) + ".jpg", ["wallet"]]);
});

test("a file that is no photo is not taken, and a refused photo sends nothing", async () => {
  const { env, act, sheet, posts } = await boot({ pages: { broadcasts: BROADCAST_PAGE }, onPost: () => ({ status: 400, body: { detail: "عکس نیست" } }) });
  await act("staff-broadcast-new");
  for (const file of [{ name: "a.pdf", type: "application/pdf", size: 1 }, { name: "b.jpg", type: "image/jpeg", size: 11 * 1024 * 1024 }]) {
    env.dispatch("change", { ...trigger({ "data-input": "staff-photo" }), files: [file], value: "x" });
    assert.ok(sheet().includes('type="file"'));
  }
  env.dispatch("change", { ...trigger({ "data-input": "staff-photo" }), files: [{ name: "c.jpg", type: "image/jpeg", size: 1 }] });
  await submit(env, "staff-broadcast");
  assert.deepEqual(posts().map(([, url]) => url), ["/api/mini/staff/broadcasts/photo"]);
});

/** The rows of the shortcuts' window as they stand: [key, is on]. */
const shortcutRows = (html) => Array.from(html.matchAll(/data-shortcut="(\w+)"[\s\S]*?aria-checked="(\w+)"/g), ([, key, on]) => [key, on === "true"]);

test("the home shows the chosen shortcuts; a switch or an arrow is saved at once and what is on stands first", async () => {
  const { env, act, posts, sheet } = await boot();
  const home = env.element("root").innerHTML;
  assert.ok(home.includes('class="tile" data-action="goto" data-view="plans"') && isSafe(home));
  assert.ok(!home.includes("رسیدها"), "a shortcut this person may not use is left out");
  await act("staff-shortcuts");
  assert.deepEqual(shortcutRows(sheet()), [["plan", true], ["user", false], ["backup", false]]);
  assert.ok(!sheet().includes('type="submit"') && sheet().includes("row-icon is-violet"), "no save button, and each row has its square");
  await act("staff-shortcut-pick", { "data-id": "backup" });
  assert.deepEqual(shortcutRows(sheet()), [["plan", true], ["backup", true], ["user", false]]);
  await act("staff-shortcut-pick", { "data-id": "user" });
  await act("staff-shortcut-move", { "data-id": "backup", "data-step": "-1" });
  await act("staff-shortcut-move", { "data-id": "backup", "data-step": "-1" });
  await act("staff-shortcut-pick", { "data-id": "plan" });
  assert.deepEqual(shortcutRows(sheet()), [["backup", true], ["user", false], ["plan", false]], "turned off, a row goes back to its own place");
  assert.deepEqual(posts().map(([, , body]) => Array.from(body.keys)), [["plan", "backup"], ["backup", "plan"], ["backup"]], "past the limit and past the top nothing is sent");
});

test("«پیش‌فرض» brings the first choice back, and is off while that is what is on", async () => {
  const { act, posts, sheet } = await boot();
  const isOff = () => /data-action="staff-shortcut-default" disabled/.test(sheet());
  await act("staff-shortcuts");
  assert.ok(!isOff());
  await act("staff-shortcut-default");
  assert.deepEqual(shortcutRows(sheet()), [["user", true], ["plan", false], ["backup", false]]);
  assert.ok(isOff());
  await act("staff-shortcut-default");
  assert.deepEqual(posts().map(([, , body]) => Array.from(body.keys)), [["user"]], "a second tap has nothing to send");
});

test("a choice of shortcuts that was not saved goes back and says why", async () => {
  const { act, sheet } = await boot({ onPost: () => ({ status: 400, body: { detail: HOSTILE } }) });
  await act("staff-shortcuts");
  await act("staff-shortcut-pick", { "data-id": "backup" });
  assert.deepEqual(shortcutRows(sheet()), [["plan", true], ["user", false], ["backup", false]]);
  assert.ok(sheet().includes('class="note"') && sheet().includes("&lt;img") && isSafe(sheet()));
});

test("quick changes are sent one after another, and only the last one decides what stays", async () => {
  const waiting = [];
  const { act, sheet, posts } = await boot({ onPost: () => new Promise((done) => waiting.push(done)) });
  await act("staff-shortcuts");
  await act("staff-shortcut-pick", { "data-id": "backup" });
  await act("staff-shortcut-pick", { "data-id": "plan" });
  assert.equal(posts().length, 1, "the second waits for the first");
  waiting.shift()({ status: 502, body: { detail: "نشد" } });
  await settle();
  waiting.shift()({ status: 200, body: { changed: true } });
  await settle();
  assert.deepEqual(Array.from(posts()[1][2].keys), ["backup"]);
  assert.deepEqual(shortcutRows(sheet()), [["backup", true], ["user", false], ["plan", false]]);
  assert.ok(!sheet().includes('class="note"'));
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
  console.log(`${tests.length} tests passed`);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
