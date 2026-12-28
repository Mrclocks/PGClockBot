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
    resellers: "reseller", plans: "plans", gift_codes: "gift", broadcast: "megaphone", nodes: "nodes",
    payment: "card", texts: "chat", backup: "download",
  };

  /** One area's pages that open in the web panel; the arrow out of the box says so. */
  function webPagesHtml(title, pages) {
    return listHtml(title, (pages || []).map((page) => rowHtml({
      title: page.label, tile: PAGE_TILES[page.id] || "external", action: "open-panel", attrs: { path: page.path }, goIcon: "external",
    })));
  }

  /** The part of one of the shop's pages that stays in the web panel, as its last row. */
  function webPageHtml(ops, id) {
    return webPagesHtml("در پنل وب", (((ops || {}).pages || {}).store || []).filter((page) => page.id === id));
  }

  const NO_PANEL = "آدرس پنل وب ثبت نشده است؛ این بخش از خود پنل باز می‌شود.";

  /* ---------- home ---------- */

  const WORK_TILES = { pending: "receipt", delivery: "failed", tickets: "ticket" };
  const WORK_SHOWN = 3;

  /** Where a waiting row leads: the screen that does the work here, else the panel's page when it has an address. */
  function workTarget(row, ops) {
    if (row.key === "pending" && ops.can_review) return { action: "finance-tab", attrs: { tab: "waiting" } };
    if (row.key === "tickets" && ops.can_tickets) return { action: "customers-tab", attrs: { tab: "support" } };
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
    return listHtml("", workRowsHtml(ops), "منتظر شما") || R.emptyHtml(["check", "green"], "کاری منتظر شما نیست.");
  }

  /** How many kinds of work wait for this person, for the bell: as many as the rows behind it. */
  function workCount(ops) {
    return ((ops && ops.work) || []).length;
  }

  function changeHtml(today) {
    const pct = today.change_pct == null ? NaN : Number(today.change_pct);
    if (!Number.isFinite(pct)) return "";
    if (pct === 0) return badge("برابر با دیروز");
    return badge(`${pct > 0 ? "▲" : "▼"} ${num(Math.abs(pct))}٪ نسبت به دیروز`, pct > 0 ? "ok" : "danger");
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

  // Where each shortcut leads; one with a ``path`` is a page of the web panel.
  const SHORTCUTS = {
    receipts: { tile: "receipt", action: "finance-tab", attrs: { tab: "waiting" }, needs: "can_review" },
    tickets: { tile: "ticket", action: "customers-tab", attrs: { tab: "support" }, needs: "can_tickets" },
    user: { tile: ["users", "blue"], action: "staff-customer-new" },
    reports: { tile: "chart", action: "finance-tab", attrs: { tab: "report" } },
    orders: { tile: "cart", action: "finance-tab", attrs: { tab: "orders" } },
    plan: { tile: "plans", action: "goto", attrs: { view: "plans" } },
    broadcast: { tile: "megaphone", action: "staff-broadcast-new" },
    gift_code: { tile: "gift", action: "staff-code-new" },
    discount: { tile: "discounts", action: "staff-discount-new" },
    my_subscription: { tile: "card" },
    resellers: { tile: "reseller", action: "customers-tab", attrs: ({ rights }) => ({ tab: rights && rights.resellers ? "resellers" : "children" }) },
    sale: { tile: "coins" }, pg_users: { tile: ["account", "blue"] }, pg_user_new: { tile: "phone" },
    pg_overview: { tile: "server" }, pg_nodes: { tile: "nodes" }, inbox: { tile: "bell" }, trial_users: { tile: ["timer", "orange"] },
    campaigns: { tile: "spark" }, club: { tile: "loyalty" }, channels: { tile: "telegram" },
    bot_settings: { tile: "bot" }, payment_settings: { tile: "card" }, staff_actions: { tile: "monitor" },
    backup: { tile: "download" }, update: { tile: ["refresh", "green"] },
  };

  /** The square of a shortcut, the same on the home and in the window that chooses it. */
  function shortcutTile(id) {
    return SHORTCUTS[id] ? SHORTCUTS[id].tile : "external";
  }

  /** The tiles this person chose, in their order. */
  function shortcuts(ops) {
    return (ops.shortcuts || []).map(({ id, label, path }) => {
      const known = SHORTCUTS[id];
      if (!known || (known.needs && !ops[known.needs]) || (path && !ops.panel_base)) return null;
      return path ? { label, tile: known.tile, action: "open-panel", attrs: { path } }
        : { ...known, label, attrs: typeof known.attrs === "function" ? known.attrs(ops) : known.attrs };
    }).filter(Boolean);
  }

  function shortcutsGroupHtml(ops) {
    if (!ops.shortcuts) return "";
    return rows.groupHtml("میان‌بر", shortcutsHtml(shortcuts(ops), "میان‌بر") || R.emptyHtml("shortcut", "میان‌بری انتخاب نشده است."), "", toolHtml("ویرایش", "staff-shortcuts", { iconName: "pencil" }));
  }

  function homeHtml({ ops, capacity }) {
    return waitingHtml(ops) + salesCardHtml(ops, { link: true }) + capacityHtml(capacity) + shopFactsHtml(ops.shop) + shortcutsGroupHtml(ops);
  }

  /* ---------- the other areas ---------- */

  /** Waiting work of «مالی» that is done in the web panel (a delivery that failed, a refund to decide). */
  function otherWorkHtml(ops) {
    const others = (ops.work || []).filter((row) => row.key !== "pending" && row.key !== "tickets");
    return listHtml("کارهای دیگر", workRowsHtml({ ...ops, work: others }));
  }

  /**
   * ``mine``: the reseller's own account rows; the platform admin buys nothing here and has none. ``hereHtml``: the
   * settings that are changed in the Mini App itself.
   */
  function settingsHtml(ops, mine, hereHtml) {
    const own = listHtml("حساب من", (mine || []).map((row) => rowHtml({ ...row, action: "goto" })));
    return own + (hereHtml || "") + webPagesHtml("در پنل وب باز می‌شود", (ops.pages || {}).settings) || R.emptyHtml("gear", NO_PANEL);
  }

  root.PGMini.staff = Object.freeze({ homeHtml, allWorkHtml, workCount, otherWorkHtml, webPageHtml, settingsHtml, shortcutTile });
})(typeof window === "object" ? window : globalThis);
