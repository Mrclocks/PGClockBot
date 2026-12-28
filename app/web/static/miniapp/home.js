/* The Mini App's customer home and account screens (docs/DESIGN_SYSTEM.md, «مینی‌اپ»). Pure functions that return
   escaped HTML; app.js hands them the data and which sections this Mini App has open. */
(function (root) {
  "use strict";

  const { core, rows, render: R } = root.PGMini;
  const { num } = core;
  const { icon, rowHtml, listHtml, groupHtml, toolHtml, shortcutsHtml, figuresHtml, figureHtml } = rows;

  /** The home row and the live reading of one service as one: the live figures win where the panel answered. */
  function mergedService(glance, live) {
    if (!live || (live.error && !live.status)) return glance;
    if (live.error) return { ...glance, admin_hold: live.admin_hold, subscription_url: live.subscription_url };
    return { ...glance, ...live };
  }

  /** The service the home opens on; ``live`` is { status, data } as app.js keeps it. */
  function primaryServiceHtml(glance, live, features, isOnly) {
    const pending = !live || live.status === "loading";
    const data = live && live.status === "ready" ? live.data : null;
    const s = mergedService(glance, data);
    const title = glance.display_name || glance.plan_name || glance.username || "سرویس";
    const failed = live && live.status === "error" ? live.error : data && data.error ? data.error_message || "اطلاعات سرویس نرسید." : "";
    return R.serviceCardHtml({ ...s, id: glance.id }, features, {
      title, dir: "auto", own: !isOnly && title !== glance.username ? glance.username : "", open: true, pending,
      noticeHtml: failed ? R.noteHtml(failed, { buttonHtml: toolHtml("دوباره", "refresh-service", { iconName: "refresh", attrs: { id: Number(glance.id) || 0 } }) }) : "",
    });
  }

  const OTHERS_MAX = 3;

  /** The customer's other services, those that need attention first, and the way to all of them. */
  function otherServicesHtml(home) {
    const seen = new Set([Number(home.primary && home.primary.id)]);
    const others = [...(home.attention || []), ...(home.recent || [])].filter((s) => {
      const isNew = !seen.has(Number(s.id));
      seen.add(Number(s.id));
      return isNew;
    }).slice(0, OTHERS_MAX);
    if (!others.length) return "";
    const all = Number(home.service_count) > others.length + 1
      ? toolHtml(`همهٔ ${num(home.service_count)} سرویس`, "goto", { attrs: { view: "services" } }) : "";
    return listHtml("سرویس‌های دیگر", others.map(R.serviceRowHtml), "", all);
  }

  function noServiceHtml(cta) {
    return `<section class="group" aria-label="سرویس من">${R.emptyHtml("svc", "هنوز سرویسی ندارید.", cta)}</section>`;
  }

  /** The purse and the points as two figures side by side; a shop without points shows the purse alone. */
  function purseHtml(c, features) {
    return figuresHtml([
      { label: "کیف پول", value: num(c.wallet), sub: c.wallet_pay_enabled === false ? "پرداخت خاموش است" : core.currency(),
        action: "goto", attrs: { view: "account" } },
      c.loyalty_enabled && { label: "امتیاز", value: num(c.points), sub: "باشگاه مشتریان",
        ...(features.club ? { action: "goto", attrs: { view: "club" } } : {}) },
    ], "کیف پول و امتیاز");
  }

  /**
   * Home: the shop's notice, the service that ends first with its two buttons, what this person may open, the purse,
   * then the other services.
   */
  function homeHtml({ customer, home, live, features, notice, shortcuts, buyCta }) {
    const c = customer || {};
    const h = home || {};
    const primary = h.primary || (h.attention || [])[0] || (h.recent || [])[0];
    const service = primary ? primaryServiceHtml(primary, live, features, Number(h.service_count) <= 1) : noServiceHtml(buyCta);
    return R.noticeBannerHtml(notice) + service + shortcutsHtml(shortcuts, "بخش‌ها") + purseHtml(c, features)
      + otherServicesHtml({ ...h, primary });
  }

  /** The purse as the screen's one figure, with the two things done with it. */
  function balanceCardHtml(c, features) {
    const buttons = [
      features.topup !== false && `<button type="button" class="btn" data-action="topup">${icon("plus", 18)}شارژ</button>`,
      features.gift !== false && `<button type="button" class="btn ghost" data-action="gift-code">${icon("gift", 18)}کد هدیه</button>`,
    ].filter(Boolean).join("");
    return `<section class="card headline" aria-label="کیف پول"><span class="muted sm">موجودی کیف پول</span>
      <p class="hero">${figureHtml(num(c.wallet), core.currency())}</p>
      ${c.wallet_pay_enabled === false ? '<p class="muted sm">پرداخت با کیف پول خاموش است</p>' : ""}
      ${buttons ? `<div class="btn-row">${buttons}</div>` : ""}</section>`;
  }

  /** The account: the purse, this person's figures, then the transactions. */
  function accountHtml({ user, customer, features, can, activity, ordersCount, topupsHtml, cashbackHtml, addHome, more }) {
    const c = customer || {};
    const joined = core.formatDate((user || {}).joined_at);
    const facts = [
      c.loyalty_enabled && rowHtml({
        title: "امتیاز", value: num(c.points), fact: true, ...(features.club ? { action: "goto", attrs: { view: "club" } } : {}) }),
      can("activity") && rowHtml({
        title: "سفارش‌های من", value: ordersCount == null ? "" : num(ordersCount), fact: true, action: "goto", attrs: { view: "orders" } }),
      features.club && rowHtml({ title: "دعوت دوستان", fact: true, action: "goto", attrs: { view: "club" } }),
      can("support") && rowHtml({
        title: "پشتیبانی", fact: true, count: (c.badges || {}).support, action: "goto", attrs: { view: "support" } }),
      addHome && rowHtml({ title: "افزودن به صفحهٔ اصلی", fact: true, action: "add-home-screen" }),
      joined && rowHtml({ title: "عضو از", value: joined, fact: true }),
    ];
    return balanceCardHtml(c, features) + listHtml("", facts, "حساب") + (cashbackHtml || "") + (topupsHtml || "")
      + groupHtml("تراکنش‌ها", activity) + (more || "");
  }

  root.PGMini.home = Object.freeze({ homeHtml, accountHtml, primaryServiceHtml, otherServicesHtml });
})(typeof window === "object" ? window : globalThis);
