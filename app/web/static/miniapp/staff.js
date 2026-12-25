/* The staff side of the Mini App (docs/DESIGN_SYSTEM.md, «مینی‌اپ»): the home of an admin or a shop's owner and the
   four areas beside it, under the panel's own names. Pure functions that return escaped HTML; app.js hands them the
   server's answers and routes every touch. */
(function (root) {
  "use strict";

  const { core, rows, render: R } = root.PGMini;
  const { esc, num } = core;
  const { rowHtml, listHtml, toolHtml, shortcutsHtml, leftBarHtml, moneyHtml, figureHtml, weekChartHtml, badge } = rows;

  /* ---------- the web panel's pages ---------- */

  const PAGE_TILES = {
    users: "users", resellers: ["users", "orange"], orders: "receipt", payments: "coins",
    plans: "plans", discounts: "tag", gift_codes: "gift", broadcast: "megaphone", nodes: "activity",
    payment: "card", texts: "pencil", backup: "download",
  };

  /** One area's pages that open in the web panel; the arrow out of the box says so. */
  function webPagesHtml(title, pages) {
    return listHtml(title, (pages || []).map((page) => rowHtml({
      title: page.label, tile: PAGE_TILES[page.id] || "external", action: "open-panel", attrs: { path: page.path }, goIcon: "external",
    })));
  }

  const NO_PANEL = "آدرس پنل وب ثبت نشده است؛ این بخش از خود پنل باز می‌شود.";

  /* ---------- home ---------- */

  const WORK_TILES = { pending: "receipt", delivery: "alert", tickets: "chat" };
  const WORK_SHOWN = 3;

  /** Where a waiting row leads: the screen that does the work here, else the panel's page when it has an address. */
  function workTarget(row, ops) {
    if (row.key === "pending" && ops.can_review) return { action: "goto", attrs: { view: "finance" } };
    if (row.key === "tickets" && ops.can_tickets) return { action: "goto", attrs: { view: "customers" } };
    return ops.panel_base ? { action: "open-panel", attrs: { path: row.path }, goIcon: "external" } : {};
  }

  function workRowsHtml(ops, limit) {
    return (ops.work || []).slice(0, limit).map((row) => rowHtml({
      title: `${num(row.count)} ${row.title}`, sub: row.detail, tile: WORK_TILES[row.key] || ["alert", "orange"], ...workTarget(row, ops),
    }));
  }

  /** «منتظر شما»: the first three kinds of waiting work, and the way to the rest. Nothing waiting, no group. */
  function waitingHtml(ops) {
    const total = (ops.work || []).length;
    const all = total > WORK_SHOWN ? toolHtml(`همهٔ ${num(total)} مورد`, "staff-work") : "";
    return listHtml("منتظر شما", workRowsHtml(ops, WORK_SHOWN), "", all);
  }

  /** Every kind of waiting work, for the window behind the bell. */
  function allWorkHtml(ops) {
    return listHtml("", workRowsHtml(ops), "منتظر شما") || R.emptyHtml("کاری منتظر شما نیست.");
  }

  /** How many things wait for this person, for the bell. */
  function workCount(ops) {
    return ((ops && ops.work) || []).reduce((sum, row) => sum + (Number(row.count) || 0), 0);
  }

  function changeHtml(today) {
    const pct = today.change_pct == null ? NaN : Number(today.change_pct);
    if (!Number.isFinite(pct)) return "";
    if (pct === 0) return badge("برابر با دیروز");
    return badge(`${pct > 0 ? "▲" : "▼"} ${num(Math.abs(pct))}٪ نسبت به دیروز`, pct > 0 ? "ok" : "warn");
  }

  /** Today's delivered sales over the last seven days; ``link`` makes the whole card the way to the report. */
  function salesCardHtml(ops, { link } = {}) {
    const today = ops.today;
    if (!today) return "";
    const line = [changeHtml(today), esc(`${num(today.orders)} سفارش`)].filter(Boolean).join(" · ");
    const inner = `<span class="sales-head"><span class="card-title">فروش امروز</span>${link ? R.icon("chevron", 16) : ""}</span>
      <strong class="hero">${figureHtml(num(today.revenue), core.currency())}</strong>
      <span class="muted sm">${line}</span>${weekChartHtml(ops.trend, "فروش هفت روز گذشته")}`;
    return link
      ? `<button type="button" class="card sales-card" data-action="finance-tab" data-tab="report">${inner}</button>`
      : `<section class="card sales-card" aria-label="فروش امروز">${inner}</section>`;
  }

  /** How much of a limit is left (or used) as a bar; a package without that limit has no bar. */
  function capacityBar(label, amount, total, unit) {
    if (!(total > 0)) return "";
    const pct = (100 * Math.max(0, amount)) / total;
    return leftBarHtml(label, `${num(Math.max(0, amount))} از ${num(total)} ${unit}`, pct, pct <= LOW_PCT ? "warn" : "");
  }

  const LOW_PCT = 20;

  /** The reseller's own package: volume, days and users, with the way to renew it. */
  function capacityHtml(d) {
    if (!d || d.is_payg) return "";
    const gb = Number(d.base_gb || 0) + Number(d.extra_gb || 0);
    const users = Number(d.base_users || 0) + Number(d.extra_users || 0);
    const usage = d.usage;
    const usedUsers = usage ? Number(usage.users) || 0 : 0;
    const days = d.days_left == null ? 0 : Number(d.days_left);
    const bars = (usage ? capacityBar("حجم مانده", Math.round(gb - Number(usage.used_gb || 0)), gb, "گیگ") : "")
      + (d.days_left == null ? "" : capacityBar("زمان مانده", days, Math.max(days, Number(d.renew_days) || 0), "روز"))
      + (usage && users > 0 ? leftBarHtml("کاربر", `${num(usedUsers)} از ${num(users)}`, (100 * usedUsers) / users, usedUsers >= users ? "warn" : "") : "");
    if (!bars) return "";
    return rows.groupHtml("ظرفیت من", `<div class="card">${bars}</div>`, "", toolHtml("تمدید", "goto", { iconName: "refresh", attrs: { view: "subscription" } }));
  }

  /** What stops the shop or runs out: the bot that is off, the prepaid credit. */
  function shopFactsHtml(shop) {
    if (!shop) return "";
    const billing = shop.billing;
    return listHtml("", [
      shop.active === false && rowHtml({ title: "ربات فروشگاه", word: "خاموش", wordTone: "danger", fact: true }),
      billing && rowHtml({
        title: "اعتبار فروشگاه", valueHtml: moneyHtml(billing.balance), fact: true, word: billing.suspended ? "مسدود" : "", wordTone: "danger" }),
    ], "وضعیت فروشگاه");
  }

  /** ``canBuy``: this person may buy a service here (a reseller; never the platform admin). */
  function shortcuts(ops, canBuy) {
    return [
      ops.can_review && { label: "رسیدها", tile: "receipt", action: "goto", attrs: { view: "finance" } },
      ops.can_tickets && { label: "پشتیبانی", tile: "chat", action: "goto", attrs: { view: "customers" } },
      { label: "گزارش", tile: "chart", action: "finance-tab", attrs: { tab: "report" } },
      canBuy ? { label: "خرید", tile: "shop", action: "goto", attrs: { view: "shop" } }
        : { label: "فروشگاه", tile: "shop", action: "goto", attrs: { view: "store" } },
    ];
  }

  function homeHtml({ ops, capacity, canBuy }) {
    return waitingHtml(ops) + salesCardHtml(ops, { link: true }) + capacityHtml(capacity) + shopFactsHtml(ops.shop)
      + rows.groupHtml("میان‌بر", shortcutsHtml(shortcuts(ops, canBuy), "میان‌بر"));
  }

  /* ---------- the other areas ---------- */

  function customersHtml(ops, deskHtml) {
    const pages = webPagesHtml("", (ops.pages || {}).customers);
    return pages + (deskHtml ? rows.groupHtml("پشتیبانی", `<div class="group-body">${deskHtml}</div>`) : "") || R.emptyHtml(NO_PANEL);
  }

  const FINANCE_TABS = [["waiting", "منتظر"], ["report", "گزارش"]];

  const STATS = [["users", "کاربر"], ["resellers", "نماینده"], ["orders", "سفارش"], ["services", "سرویس"], ["plans", "پلن"]];

  function reportHtml(ops) {
    const s = ops.stats || {};
    const facts = [
      rowHtml({ title: "درآمد", valueHtml: moneyHtml(s.revenue), fact: true }),
      ...STATS.filter(([key]) => s[key] != null).map(([key, label]) => rowHtml({ title: label, value: num(s[key]), fact: true })),
    ];
    return salesCardHtml(ops) + listHtml("از ابتدا تا امروز", facts);
  }

  function financeHtml({ ops, tab, queueHtml }) {
    const waiting = (ops.work || []).find((row) => row.key === "pending");
    const tabs = rows.tabsHtml(FINANCE_TABS.map(([id, label]) =>
      ({ id, label, count: id === "waiting" && waiting ? waiting.count : 0 })), tab, "finance-tab", "بخش‌های مالی");
    if (tab === "report") return tabs + reportHtml(ops);
    const others = (ops.work || []).filter((row) => row.key !== "pending" && row.key !== "tickets");
    return tabs + (queueHtml || "") + listHtml("کارهای دیگر", workRowsHtml({ ...ops, work: others }))
      + webPagesHtml("در پنل وب باز می‌شود", (ops.pages || {}).finance);
  }

  function storeHtml(ops) {
    return webPagesHtml("در پنل وب باز می‌شود", (ops.pages || {}).store) || R.emptyHtml(NO_PANEL);
  }

  /** ``mine``: the reseller's own account rows; the platform admin buys nothing here and has none. */
  function settingsHtml(ops, mine) {
    const own = listHtml("حساب من", (mine || []).map((row) => rowHtml({ ...row, action: "goto" })));
    return own + webPagesHtml("در پنل وب باز می‌شود", (ops.pages || {}).settings) || R.emptyHtml(NO_PANEL);
  }

  root.PGMini.staff = Object.freeze({ homeHtml, allWorkHtml, workCount, customersHtml, financeHtml, storeHtml, settingsHtml });
})(typeof window === "object" ? window : globalThis);
