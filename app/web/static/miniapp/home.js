/* The Mini App's customer home and account screens (docs/DESIGN_SYSTEM.md, «مینی‌اپ»). Pure functions that return
   escaped HTML; app.js hands them the data and which sections this Mini App has open. */
(function (root) {
  "use strict";

  const { core, rows, render: R } = root.PGMini;
  const { esc, num } = core;
  const { icon, rowHtml, listHtml, groupHtml, moneyHtml, whoHtml, stateHtml } = rows;

  /** The home row and the live reading of one service as one: the live figures win where the panel answered. */
  function mergedService(glance, live) {
    if (!live || (live.error && !live.status)) return glance;
    if (live.error) return { ...glance, admin_hold: live.admin_hold, subscription_url: live.subscription_url };
    return { ...glance, ...live };
  }

  /** What the panel says about the service the home opens on; ``live`` is { status, data } as app.js keeps it. */
  function primaryServiceHtml(glance, live, features, isOnly) {
    const pending = !live || live.status === "loading";
    const data = live && live.status === "ready" ? live.data : null;
    const s = mergedService(glance, data);
    const [word, tone] = R.serviceState(s);
    const title = glance.display_name || glance.plan_name || glance.username || "سرویس";
    const own = !isOnly && title !== glance.username ? ` · <bdi dir="ltr">${esc(glance.username)}</bdi>` : "";
    const left = R.serviceLeftHtml(s);
    const failed = live && live.status === "error" ? live.error : data && data.error ? data.error_message || "اطلاعات سرویس دریافت نشد." : "";
    const wait = pending && !s.traffic ? '<span class="left is-waiting" aria-hidden="true"></span>' : "";
    return `<section class="group" aria-label="سرویس من">
      <button type="button" class="card service-card" data-action="open-service" data-id="${Number(glance.id) || 0}">
        <span class="service-card-name"><strong dir="auto">${esc(title)}</strong><span class="muted sm">${stateHtml(word, tone)}${own}</span></span>
        ${wait}${left}${failed ? `<span class="inline-error">${esc(failed)}</span>` : ""}
      </button>
      ${R.serviceButtonsHtml(s, features, { pending })}
    </section>`;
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
      ? rowHtml({ title: "همهٔ سرویس‌ها", value: num(home.service_count), fact: true, action: "goto", attrs: { view: "services" } }) : "";
    return listHtml("سرویس‌های دیگر", [...others.map(R.serviceRowHtml), all]);
  }

  function noServiceHtml(cta) {
    return `<section class="group" aria-label="سرویس من">${R.emptyHtml("هنوز سرویسی ندارید.", cta)}</section>`;
  }

  function walletRow(customer, action) {
    return rowHtml({
      title: "کیف پول", valueHtml: moneyHtml(customer.wallet), fact: true,
      sub: customer.wallet_pay_enabled === false ? "پرداخت با کیف پول خاموش است" : "", ...action,
    });
  }

  function pointsRow(customer, canClub, title) {
    if (!customer.loyalty_enabled) return "";
    return rowHtml({ title, value: num(customer.points), fact: true, ...(canClub ? { action: "goto", attrs: { view: "club" } } : {}) });
  }

  /**
   * Home: the shop's notice, the service that ends first with its two buttons, the other services, the purse, then the
   * sections. ``sections`` and ``shopHtml`` are what this person may open.
   */
  function homeHtml({ customer, home, live, features, notice, sections, shopHtml, buyCta }) {
    const c = customer || {};
    const h = home || {};
    const primary = h.primary || (h.attention || [])[0] || (h.recent || [])[0];
    const service = primary ? primaryServiceHtml(primary, live, features, Number(h.service_count) <= 1) : noServiceHtml(buyCta);
    const purse = [walletRow(c, { action: "goto", attrs: { view: "account" } }), pointsRow(c, features.club, "امتیاز باشگاه")];
    return R.noticeBannerHtml(notice) + service + otherServicesHtml({ ...h, primary })
      + listHtml("", purse, "کیف پول و امتیاز") + (shopHtml || "") + R.sectionsHtml(sections);
  }

  /** The account: who this is, the two things done with the purse, its figures, then the transactions. */
  function accountHtml({ user, customer, features, can, activity, ordersCount, topupsHtml, cashbackHtml, addHome, more }) {
    const u = user || {};
    const c = customer || {};
    const joined = core.formatDate(u.joined_at);
    const buttons = [
      features.topup !== false && `<button type="button" class="btn" data-action="topup">${icon("plus", 18)}شارژ کیف پول</button>`,
      features.gift !== false && `<button type="button" class="btn ghost" data-action="gift-code">${icon("gift", 18)}کد هدیه</button>`,
    ].filter(Boolean).join("");
    const facts = [
      walletRow(c),
      pointsRow(c, features.club, "امتیاز") || (features.club && rowHtml({ title: "دعوت دوستان", fact: true, action: "goto", attrs: { view: "club" } })),
      can("activity") && rowHtml({
        title: "سفارش‌های من", value: ordersCount == null ? "" : num(ordersCount), fact: true, action: "goto", attrs: { view: "orders" } }),
      can("support") && rowHtml({
        title: "پشتیبانی", fact: true, count: (c.badges || {}).support, action: "goto", attrs: { view: "support" } }),
      addHome && rowHtml({ title: "افزودن به صفحهٔ اصلی گوشی", fact: true, action: "add-home-screen" }),
    ];
    return whoHtml(u.name || "حساب من", { dir: "auto", sub: joined ? `${u.role === "reseller" ? "عضو" : "مشتری"} از ${joined}` : "" })
      + (buttons ? `<div class="btn-row">${buttons}</div>` : "")
      + listHtml("", facts, "حساب") + (cashbackHtml || "") + (topupsHtml || "")
      + groupHtml("تراکنش‌ها", activity) + (more || "");
  }

  root.PGMini.home = Object.freeze({ homeHtml, accountHtml, primaryServiceHtml, otherServicesHtml });
})(typeof window === "object" ? window : globalThis);
