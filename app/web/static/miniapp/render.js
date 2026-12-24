/* Mini App views as escaped HTML strings. Pure functions: no DOM, no network. */
(function (root) {
  "use strict";

  const core = root.PGMini.core;
  const { esc, num, money, faDigits } = core;

  const STROKE = 'fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"';
  const ICON_PATHS = {
    home: '<path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"/>',
    svc: '<path d="m12 3 9 5-9 5-9-5z"/><path d="m3 13 9 5 9-5"/>',
    shop: '<path d="M5 8h14l-1 12H6z"/><path d="M9 8V6a3 3 0 0 1 6 0v2"/>',
    account: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    store: '<path d="M4 10v10h16V10"/><path d="M3 10 5 4h14l2 6z"/>',
    ops: '<circle cx="12" cy="12" r="3"/><path d="M12 3v2M12 19v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M3 12h2M19 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    refresh: '<path d="M20 11a8 8 0 0 0-14.5-4.5L4 8"/><path d="M4 4v4h4"/><path d="M4 13a8 8 0 0 0 14.5 4.5L20 16"/><path d="M20 20v-4h-4"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    timer: '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2 2M9 2h6"/>',
    auto: '<path d="M20 11a8 8 0 0 0-14.5-4.5L4 8"/><path d="M4 4v4h4"/><path d="M12 8v4l2 2"/>',
    cancel: '<circle cx="12" cy="12" r="9"/><path d="m9 9 6 6M15 9l-6 6"/>',
    chevron: '<path d="m15 6-6 6 6 6"/>',
    shortcut: '<rect x="6" y="2" width="12" height="20" rx="2.5"/><path d="M12 9v6M9 12h6"/>',
    wheel: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2"/><path d="M12 3v7M12 14v7M3 12h7M14 12h7M5.6 5.6l5 5M13.4 13.4l5 5M18.4 5.6l-5 5M10.6 13.4l-5 5"/>',
    // RTL: "back" points right.
    back: '<path d="m9 6 6 6-6 6"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
    close: '<path d="M6 6l12 12M18 6 6 18"/>',
    chat: '<path d="M4 5h16v11H9l-5 4z"/><path d="M8 9h8M8 12h5"/>',
    gift: '<path d="M4 11h16v9H4zM3 7h18v4H3zM12 7v13"/><path d="M12 7c-1.5-3-5-3-5-1s3 1 5 1c2 0 5 1 5-1s-3.5-2-5 1"/>',
    wallet: '<rect x="3" y="6" width="18" height="14" rx="3"/><path d="M3 10h18"/><path d="M16.5 15h.01"/>',
    book: '<path d="M3 5h6a3 3 0 0 1 3 3v12a2 2 0 0 0-2-2H3z"/><path d="M21 5h-6a3 3 0 0 0-3 3v12a2 2 0 0 1 2-2h7z"/>',
    headset: '<path d="M4 13a8 8 0 0 1 16 0"/><path d="M4 13h3v6H5a1 1 0 0 1-1-1z"/><path d="M20 13h-3v6h2a1 1 0 0 0 1-1z"/>',
    users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.5a3.5 3.5 0 0 1 0 7M18 14a6 6 0 0 1 3.5 6"/>',
    chart: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
    receipt: '<path d="M6 3h12v18l-3-2-3 2-3-2-3 2z"/><path d="M9 8h6M9 12h6"/>',
    bell: '<path d="M18 16v-5a6 6 0 0 0-12 0v5l-2 2h16z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
    pencil: '<path d="M4 20l1-4L16 5l3 3L8 19z"/><path d="M14 7l3 3"/>',
    help: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.3 2.4c-.5.2-.8.6-.8 1.1v.5"/><path d="M12 17v.01"/>',
    megaphone: '<path d="M3 11v2a1 1 0 0 0 1 1h3l7 4V6L7 10H4a1 1 0 0 0-1 1z"/><path d="M18 9a4 4 0 0 1 0 6"/>',
    tag: '<path d="M3 12V4h8l10 10-8 8z"/><path d="M7.5 8.5h.01"/>',
    link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="3"/><path d="M16 5V4a1 1 0 0 0-1-1H5a2 2 0 0 0-2 2v10a1 1 0 0 0 1 1h1"/>',
    share: '<path d="M12 15V4M8 7l4-4 4 4"/><path d="M5 12v7a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-7"/>',
    qr: '<rect x="4" y="4" width="6" height="6" rx="1"/><rect x="14" y="4" width="6" height="6" rx="1"/><rect x="4" y="14" width="6" height="6" rx="1"/><path d="M14 14h2v2M20 14v6h-6v-2"/>',
    check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    more: '<path d="m6 9 6 6 6-6"/>',
    save: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    send: '<path d="M20 4 3 11l6 3 3 6z"/><path d="m9 14 11-10"/>',
    next: '<path d="m15 6-6 6 6 6"/>',
    pause: '<rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/>',
    play: '<path d="M8 5v14l11-7z"/>',
    swap: '<path d="M4 8h13l-3-3M20 16H7l3 3"/>',
    external: '<path d="M14 4h6v6M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
  };

  // Shortcut tile colours; each is a CSS class with a light and a dark variant.
  const TONES = new Set(["brand", "green", "blue", "purple", "teal", "pink", "amber", "sky", "red"]);

  function icon(name, size) {
    const s = Number(size) || 20;
    return `<svg aria-hidden="true" focusable="false" width="${s}" height="${s}" viewBox="0 0 24 24" ${STROKE}>${ICON_PATHS[name] || ICON_PATHS.home}</svg>`;
  }

  /** One choice out of a few, as chips on the page: a phone's own picker would leave the design. */
  function pickList(name, label, choices) {
    return `<div class="pick-list" role="radiogroup" aria-label="${esc(label)}">${choices.map((c) =>
      `<label class="chip"><input type="radio" name="${esc(name)}" value="${esc(c.value)}"${c.on ? " checked" : ""}><span>${esc(c.label)}</span></label>`).join("")}</div>`;
  }

  function isOnHoldStatus(status) {
    const s = String(status || "").toLowerCase().replace(/-/g, "_");
    return s === "on_hold" || s === "onhold";
  }

  function statusTone(status) {
    const s = String(status || "").toLowerCase();
    if (s === "active") return "ok";
    if (s === "limited" || s === "disabled" || isOnHoldStatus(s)) return "warn";
    if (s === "expired") return "danger";
    return "";
  }

  function badge(text, tone) {
    return `<span class="badge${tone ? " is-" + esc(tone) : ""}">${esc(text)}</span>`;
  }

  function meterTone(pct) {
    if (pct >= 90) return "danger";
    if (pct >= 75) return "warn";
    return "";
  }

  /** 0–100 as a whole number, or null when the panel did not report usage. */
  function clampPct(pct) {
    if (pct == null || pct === "" || !Number.isFinite(Number(pct))) return null;
    return Math.max(0, Math.min(100, Math.round(Number(pct))));
  }

  const RING_RADIUS = 18;
  const RING_LENGTH = 2 * Math.PI * RING_RADIUS;

  /** Used traffic as a ring; the centre holds ``center`` (markup the caller already escaped) or the percentage. */
  function ringHtml(pct, { size, center } = {}) {
    const value = clampPct(pct);
    const px = Number(size) || 52;
    const tone = value != null && meterTone(value) ? "is-" + meterTone(value) : "";
    const used = value == null ? 0 : (RING_LENGTH * value) / 100;
    const label = value == null ? "مصرف نامشخص" : `${num(value)}٪ حجم مصرف شده`;
    const inner = center != null ? center : value == null ? icon("svc", 18) : esc(num(value) + "٪");
    return `<span class="ring ${tone}" style="width:${px}px;height:${px}px" role="img" aria-label="${esc(label)}">
      <svg aria-hidden="true" focusable="false" viewBox="0 0 44 44" width="${px}" height="${px}"><circle class="ring-track" cx="22" cy="22" r="${RING_RADIUS}"/>${used > 0 ? `<circle class="ring-value" cx="22" cy="22" r="${RING_RADIUS}" stroke-dasharray="${used.toFixed(1)} ${RING_LENGTH.toFixed(1)}"/>` : ""}</svg>
      <span class="ring-center">${inner}</span>
    </span>`;
  }

  /* ---------- brand, notice and shortcuts ---------- */

  const LOGO_PATH = /^\/media\/uploads\/[A-Za-z0-9_-]{1,96}\.jpg$/;

  function brandInitial(name) {
    const first = Array.from(String(name || "").trim())[0];
    return first || "؟";
  }

  /** Shop logo: the bot's profile photo when it loads, else the name's first letter. */
  function brandLogoHtml(brand) {
    const b = brand || {};
    const logo = LOGO_PATH.test(String(b.logo_url || "")) ? b.logo_url : "";
    return `<span class="brand-logo" aria-hidden="true"><span class="brand-initial">${esc(brandInitial(b.name))}</span>${logo ? `<img src="${esc(logo)}" alt="" data-brand-logo="1">` : ""}</span>`;
  }

  /** The support circle at the header's end, with the count of answers waiting to be read. */
  function supportButtonHtml(count) {
    const counter = badgeCountHtml(count, "head-count");
    return `<button type="button" class="head-btn" data-action="goto" data-view="support" aria-label="پشتیبانی">${icon("headset", 20)}${counter}</button>`;
  }

  /**
   * Top of every home screen: the brand capsule (logo, shop name, and the caption or else the role
   * under it), the support circle when ``support`` is given, then the greeting.
   */
  function brandHeaderHtml(brand, { greeting, role, support } = {}) {
    const b = brand || {};
    const line = String(b.tagline || "").trim() || role || "";
    return `<header class="brand-head">
      <div class="brand-id">${brandLogoHtml(b)}
        <div class="brand-text"><strong>${esc(b.name || "مینی‌اپ")}</strong>${line ? `<span class="brand-sub"><i class="brand-dot" aria-hidden="true"></i><span>${esc(line)}</span></span>` : ""}</div>
      </div>
      ${support ? supportButtonHtml(support.count) : ""}
    </header>
    ${greeting ? `<p class="greeting"><span class="muted sm">خوش آمدید</span><strong>${esc(greeting)}</strong></p>` : ""}`;
  }

  function noticeBannerHtml(text) {
    const s = String(text || "").trim();
    if (!s) return "";
    return `<section class="promo" aria-label="اطلاعیهٔ فروشگاه">
      <span class="promo-icon">${icon("megaphone", 22)}</span>
      <span class="promo-body"><span class="sm">اطلاعیهٔ فروشگاه</span><strong>${esc(s)}</strong></span>
    </section>`;
  }

  /** One shortcut tile; ``item.attrs`` are extra data-* pairs for the click handler. */
  const BADGE_MAX = 99;

  /** A count on a tile or a header circle («۳», or «۹۹+»); nothing for zero or a bad value. */
  function badgeCountHtml(count, className = "shortcut-badge") {
    const n = Math.floor(Number(count));
    if (!Number.isFinite(n) || n <= 0) return "";
    const text = n > BADGE_MAX ? num(BADGE_MAX) + "+" : num(n);
    return `<span class="${className}" aria-hidden="true">${esc(text)}</span><span class="visually-hidden">، ${esc(text)} مورد</span>`;
  }

  function shortcutHtml(item) {
    const tone = TONES.has(item.tone) ? item.tone : "brand";
    const attrs = Object.entries(item.attrs || {})
      .map(([key, value]) => ` data-${esc(key)}="${esc(value)}"`).join("");
    return `<button type="button" class="shortcut" data-action="${esc(item.action)}"${attrs}>
      <span class="shortcut-icon tone-${tone}">${icon(item.icon, 22)}</span>${badgeCountHtml(item.badge)}
      <span class="shortcut-label">${esc(item.label)}</span>
    </button>`;
  }

  function shortcutsHtml(items, title) {
    const list = (items || []).filter(Boolean);
    if (!list.length) return "";
    return `<section class="shortcuts-card" aria-label="${esc(title || "دسترسی سریع")}">
      <h2 class="section-title">${esc(title || "دسترسی سریع")}</h2>
      <div class="shortcut-grid">${list.map(shortcutHtml).join("")}</div>
    </section>`;
  }

  /** Remaining-time label — never map on_hold + null days to «نامحدود». */
  function expireDaysLabel(s) {
    if (s && s.expire_days_label) return faDigits(s.expire_days_label);
    if (s && s.expire_days != null) return num(s.expire_days) + " روز";
    if (s && (s.pending_start || isOnHoldStatus(s.status))) return "پس از اتصال";
    if (!s || s.error || !s.status || s.status === "—") return "—";
    return "نامحدود";
  }

  /** What the panel reported, or "" when it reported nothing («—» on the wire): an unknown value is not written. */
  function known(value) {
    const text = String(value == null ? "" : value).trim();
    return text === "—" ? "" : text;
  }

  function serviceStatusBadge(s) {
    if (s.admin_hold) return badge("غیرفعال توسط مدیریت", "danger");
    if (s.is_cancelled) return badge("لغوشده", "danger");
    if (s.cancellation_pending) return badge("در انتظار لغو", "warn");
    return badge(known(s.status_fa) || known(s.status) || "نامشخص", statusTone(s.status));
  }

  function serviceErrorHtml(s) {
    if (!s.error) return "";
    return `<p class="inline-error" role="status">${esc(s.error_message || "دریافت اطلاعات سرویس ناموفق بود؛ دوباره تلاش کنید.")}</p>`;
  }

  const DAYS_DANGER = 1;
  const DAYS_WARN = 3;

  /** Colour for the days left: red on the last day, amber within three days. */
  function daysTone(days) {
    if (days == null || days === "" || !Number.isFinite(Number(days))) return "";
    if (Number(days) <= DAYS_DANGER) return "danger";
    return Number(days) <= DAYS_WARN ? "warn" : "";
  }

  function daysHtml(text, days) {
    const tone = daysTone(days);
    return `<span class="days${tone ? " is-" + tone : ""}">${esc(text)}</span>`;
  }

  /** Time left in a service row, after a clock. */
  function svcDaysHtml(text, days) {
    return `<span class="svc-days">${icon("clock", 14)}${daysHtml(text, days)}</span>`;
  }

  /** The customer's own label for a service when they set one, else the panel username (left to right). */
  function serviceNameHtml(s) {
    const own = String((s && s.display_name) || "").trim();
    return own ? `<strong dir="auto">${esc(own)}</strong>` : `<strong dir="ltr">${esc((s && s.username) || "—")}</strong>`;
  }

  /** Usage and time left under a service's name; nothing when the panel answered with neither. */
  function svcMetaHtml(usage, daysText, days) {
    const left = known(daysText) ? svcDaysHtml(daysText, days) : "";
    return usage || left ? `<span class="svc-row-meta"><span>${esc(usage)}</span>${left}</span>` : "";
  }

  function serviceRowHtml(s) {
    const id = Number(s.id) || 0;
    return `<button type="button" class="svc-row" data-action="open-service" data-id="${id}">
      ${ringHtml(s.traffic_pct)}
      <span class="svc-row-body">
        <span class="svc-row-head">${serviceNameHtml(s)}${serviceStatusBadge(s)}</span>
        ${svcMetaHtml(faDigits(known(s.traffic)), expireDaysLabel(s), s.expire_days)}
        ${serviceErrorHtml(s)}
      </span>
    </button>`;
  }

  function glanceRowHtml(g) {
    const id = Number(g.id) || 0;
    const tone = g.is_cancelled ? "danger" : g.cancellation_pending ? "warn" : statusTone(g.status);
    return `<button type="button" class="svc-row is-glance" data-action="open-service" data-id="${id}">
      <span class="svc-avatar${tone ? " is-" + tone : ""}">${icon("svc", 22)}</span>
      <span class="svc-row-body">
        <span class="svc-row-head">${serviceNameHtml(g)}${serviceStatusBadge(g)}</span>
        <span class="svc-row-meta">${svcDaysHtml(faDigits(g.remaining_label || "—"), g.days_left)}${icon("chevron", 16)}</span>
      </span>
    </button>`;
  }

  function attentionCardHtml(g) {
    const id = Number(g.id) || 0;
    const ended = ["expired", "limited"].includes(String(g.status || "").toLowerCase());
    const title = ended ? "سرویس به پایان رسیده" : "سرویس رو به پایان است";
    return `<div class="notice is-warn" role="status">
      <span class="notice-icon">${icon("clock", 20)}</span>
      <div class="notice-body"><strong>${esc(title)}: <bdi class="notice-name" dir="${g.display_name ? "auto" : "ltr"}">${esc(g.display_name || g.username || "—")}</bdi></strong>
        <span>${esc(faDigits(g.remaining_label || ""))}</span></div>
      <button type="button" class="btn sm is-warn" data-action="open-service" data-id="${id}" data-then="renew">${icon("refresh", 18)}تمدید</button>
    </div>`;
  }

  /** Expiry in the Persian calendar; the server's label only for cases without a date (on hold). */
  function expireDateText(s) {
    const date = core.formatDate(s.expire_at);
    if (date) return date;
    // On hold the clock starts at the first connection; the days left sit in the tile beside this one.
    if (s.pending_start) return "پس از اولین اتصال";
    // «·» between Persian digits reads as «۰», so the server's separator becomes «،».
    return faDigits(String(s.expire || "—").replace(/\s*·\s*/g, "، "));
  }

  /** One fact of the service; nothing when the panel did not report it. */
  function factTile(label, html, title) {
    return known(html.replace(/<[^>]*>/g, ""))
      ? `<div class="tile"><span>${label}</span><strong${title ? ` title="${esc(title)}"` : ""}>${html}</strong></div>` : "";
  }

  function momentTile(label, iso) {
    return factTile(label, esc(core.formatRelative(iso) || ""), core.formatDateTime(iso));
  }

  function serviceFactsHtml(s) {
    const tiles = [
      factTile("زمان باقی‌مانده", daysHtml(expireDaysLabel(s), s.expire_days)),
      factTile("انقضا", esc(expireDateText(s))),
      momentTile("آخرین اتصال", s.online_at),
      momentTile("آخرین آپدیت اشتراک", s.sub_updated_at),
      factTile("برنامه", s.client_app ? `<bdi dir="ltr">${esc(s.client_app)}</bdi>` : ""),
      momentTile("اولین اتصال", s.first_connected_at),
    ].join("");
    return tiles ? `<div class="tile-grid">${tiles}</div>` : "";
  }

  /** The ring says what is left, or how much was used, and the line under it the usage; both only when it is known. */
  function usageRingHtml(s) {
    const pct = clampPct(s.traffic_pct);
    const used = faDigits(known(s.traffic));
    const left = faDigits(known(s.traffic_left));
    if (pct == null && !used && !left) return "";
    const center = left
      ? `<span class="muted sm">باقی‌مانده</span><strong class="usage-left">${esc(left)}</strong>`
      : `<span class="muted sm">مصرف</span><strong${pct == null ? ' class="usage-left"' : ""}>${esc(pct == null ? used : num(pct) + "٪")}</strong>`;
    const line = used ? `<p class="usage-line">${esc(`مصرف: ${used}${left && pct != null ? ` (${num(pct)}٪)` : ""}`)}</p>` : "";
    return `<div class="usage-ring">${ringHtml(s.traffic_pct, { size: 168, center })}</div>${line}`;
  }

  function serviceUsageHtml(s) {
    const fetched = s.info_fetched_at ? core.formatDateTime(s.info_fetched_at) : "";
    return `<section class="card usage-card" aria-label="مصرف سرویس">
      <div class="card-head">${serviceStatusBadge(s)}${fetched ? `<span class="muted sm">به‌روز: ${esc(fetched)}</span>` : ""}</div>
      ${usageRingHtml(s)}${serviceFactsHtml(s)}
      ${serviceErrorHtml(s)}
    </section>`;
  }

  /** Host only: the full link is a credential and must not sit on screen (screenshots). */
  function maskedUrl(url) {
    try {
      return new URL(url).host + "/•••";
    } catch (_) {
      return "•••";
    }
  }

  function serviceLinkHtml(s, features) {
    const id = Number(s.id) || 0;
    const url = core.safeUrl(s.subscription_url);
    if (!url) return "";
    return `<section class="card" aria-label="لینک اشتراک">
      <div class="card-head"><h2 class="card-title">لینک اشتراک</h2>
        <button type="button" class="link-btn" data-action="guides" data-id="${id}">راهنمای اتصال</button></div>
      <div class="link-box" dir="ltr">${icon("link", 16)}<span>${esc(maskedUrl(url))}</span></div>
      <div class="btn-row">
        <button type="button" class="btn" data-action="copy-link" data-id="${id}">${icon("copy", 18)}کپی لینک</button>
        ${features.qr ? `<button type="button" class="btn ghost" data-action="show-qr" data-id="${id}">${icon("qr", 18)}QR کد</button>` : ""}
        <button type="button" class="btn ghost" data-action="open-link" data-id="${id}">${icon("link", 18)}باز کردن</button>
      </div>
    </section>`;
  }

  function actionRow(action, id, iconName, label, extra) {
    const x = extra || {};
    const tone = x.danger ? "red" : TONES.has(x.tone) ? x.tone : "brand";
    return `<button type="button" class="list-row${x.danger ? " is-danger" : ""}" data-action="${esc(action)}" data-id="${id}"${x.kind ? ` data-kind="${esc(x.kind)}"` : ""}>
      <span class="row-icon tone-${tone}">${icon(iconName)}</span><span class="list-row-label">${esc(label)}</span>${icon("chevron", 16)}
    </button>`;
  }

  /** On/off for the service's low-volume and low-time alerts; the switch is the row's only control. */
  function alertSwitchHtml(s) {
    const id = Number(s.id) || 0;
    const on = !s.alerts_muted;
    return `<div class="list-row switch-row">
      <span class="row-icon tone-amber">${icon("bell")}</span>
      <span class="list-row-label" id="alerts-label-${id}">هشدار کم شدن حجم و زمان<span class="muted sm">${on ? "پیش از تمام شدن خبرتان می‌کنیم" : "برای این سرویس پیامی نمی‌فرستیم"}</span></span>
      <button type="button" class="switch" role="switch" aria-checked="${on}" aria-labelledby="alerts-label-${id}" data-action="service-alerts" data-id="${id}"><span class="switch-track"><span class="switch-thumb"></span></span></button>
    </div>`;
  }

  function serviceNameFormHtml(s) {
    const current = String((s && s.display_name) || "");
    return `<form class="code-form" data-form="service-name" data-id="${Number(s.id) || 0}">
      <p class="muted sm">نامی که فقط خودتان می‌بینید؛ نام سرویس در پنل (<bdi dir="ltr">${esc(s.username || "—")}</bdi>) و لینک اشتراک عوض نمی‌شود.</p>
      <label class="form-field"><span>نام سرویس</span>
        <input type="text" name="name" maxlength="32" autocomplete="off" dir="auto" value="${esc(current)}" placeholder="مثلاً گوشی مامان"></label>
      <button type="submit" class="btn block">${icon("save", 18)}ذخیره</button>
      ${current ? '<button type="button" class="btn block is-danger" data-action="service-name-clear">' + icon("close", 18) + 'برداشتن نام</button>' : ""}
    </form>`;
  }

  /** Staff turned the service off: say why; the time left is kept and nothing can be changed meanwhile. */
  function adminHoldNoticeHtml(s) {
    if (!s.admin_hold) return "";
    const reason = String(s.admin_hold.reason || "").trim();
    return `<div class="notice is-danger" role="status"><span class="notice-icon">${icon("pause", 20)}</span>
      <div class="notice-body"><strong>این سرویس توسط مدیریت غیرفعال شده است</strong>
        ${reason ? `<span>علت: <bdi dir="auto">${esc(reason)}</bdi></span>` : ""}
        <span>زمان باقی‌مانده حفظ می‌شود. تا فعال شدن دوباره، هیچ تغییری روی این سرویس ممکن نیست.</span></div></div>`;
  }

  function serviceActionsHtml(s, features) {
    if (s.admin_hold) return "";
    const id = Number(s.id) || 0;
    const open = !s.is_cancelled && !s.cancellation_pending;
    const rows = [];
    if (open && features.walletPay) rows.push(actionRow("renew", id, "refresh", "تمدید سرویس"));
    if (open && features.walletPay && s.addons_allowed) {
      rows.push(actionRow("addons", id, "plus", "افزایش حجم", { kind: "volume", tone: "blue" }));
      rows.push(actionRow("addons", id, "timer", "افزایش زمان", { kind: "duration", tone: "purple" }));
    }
    if (features.manage !== false) {
      if (open && s.auto_renew_allowed) rows.push(actionRow("automation", id, "auto", "تمدید خودکار", { tone: "teal" }));
      if (open && s.reservation_allowed) rows.push(actionRow("reservation", id, "clock", "رزرو بسته", { tone: "green" }));
      if (open && s.link_reset_allowed) rows.push(actionRow("link-reset", id, "link", "تغییر لینک اشتراک", { tone: "blue" }));
      if (open && s.emergency_allowed) rows.push(actionRow("emergency", id, "gift", "سرویس اضطراری", { tone: "amber" }));
    }
    rows.push(...serviceControlRows(s));
    if (open) {
      rows.push(actionRow("service-name", id, "pencil", s.display_name ? "تغییر نام سرویس" : "نام‌گذاری سرویس", { tone: "pink" }));
      rows.push(alertSwitchHtml(s));
    }
    if (features.manage !== false) {
      rows.push(actionRow("cancellation", id, "cancel", s.is_cancelled || s.cancellation_pending ? "وضعیت درخواست لغو" : "درخواست لغو سرویس", { danger: true }));
    }
    return rows.length ? `<section class="card list-card" aria-label="عملیات سرویس"><h2 class="card-title">مدیریت سرویس</h2>${rows.join("")}</section>` : "";
  }

  /** Transfer and freeze rows, only as the server offers them for this service right now. */
  function serviceControlRows(s) {
    const c = s.controls || {};
    const id = Number(s.id) || 0;
    const rows = [];
    if (c.freeze === "pause") rows.push(actionRow("service-freeze", id, "pause", "توقف موقت سرویس", { tone: "sky" }));
    if (c.transfer === "start") rows.push(actionRow("service-transfer", id, "swap", "انتقال به شخص دیگر", { tone: "purple" }));
    if (c.transfer === "cancel") rows.push(actionRow("service-transfer-cancel", id, "swap", "لغو لینک انتقال", { tone: "purple" }));
    return rows;
  }

  /** A paused service says until when and offers to go on now; a change still being applied says so. */
  function freezeNoticeHtml(s) {
    const state = s.controls && s.controls.freeze_state;
    if (!state) return "";
    if (!state.frozen) {
      return `<div class="notice" role="status"><span class="notice-icon">${icon("pause", 20)}</span>
        <div class="notice-body"><strong>تغییر وضعیت توقف در حال اعمال است</strong><span>تا چند دقیقهٔ دیگر روی سرویس اعمال می‌شود.</span></div></div>`;
    }
    const until = core.formatDate(state.resume_by);
    const resume = s.controls.freeze === "resume"
      ? `<button type="button" class="btn sm" data-action="service-resume" data-id="${Number(s.id) || 0}">${icon("play", 18)}ادامه</button>` : "";
    return `<div class="notice" role="status"><span class="notice-icon">${icon("pause", 20)}</span>
      <div class="notice-body"><strong>سرویس متوقف است</strong><span>${until ? `روز ${esc(until)} خودکار ادامه پیدا می‌کند؛ ` : ""}روزهای باقی‌مانده حفظ شده‌اند.</span></div>${resume}</div>`;
  }

  /** Days to pause for, as chips with one primary submit; the server checks the range again. */
  function freezeSheetHtml(s) {
    const id = Number(s.id) || 0;
    const days = ((s.controls && s.controls.freeze_days) || []).map(Number).filter((d) => Number.isInteger(d) && d > 0);
    if (!days.length) return errorHtml("توقف موقت برای این سرویس در دسترس نیست.");
    return `<form class="topup-form" data-form="service-freeze" data-id="${id}">
      <p class="muted sm">در مدت توقف سرویس وصل نمی‌شود و روزهای باقی‌مانده‌اش حفظ می‌شود. هر وقت بخواهید از صفحهٔ سرویس ادامه‌اش می‌دهید؛ در پایان مهلت هم خودکار فعال می‌شود.</p>
      <fieldset class="field-group"><legend>چند روز متوقف شود؟</legend>
        <div class="chip-grid">${days.map((d, i) => `<label class="chip"><input type="radio" name="days" value="${d}"${i === 0 ? " checked" : ""}><span>${esc(num(d))} روز</span></label>`).join("")}</div>
      </fieldset>
      <button type="submit" class="btn block">${icon("pause", 18)}توقف سرویس</button>
    </form>`;
  }

  /** Before the link: what a transfer does. After: the one-time link to copy or share. */
  function transferSheetHtml(s, result) {
    const id = Number(s.id) || 0;
    if (!result) {
      const hours = Number(s.controls && s.controls.transfer_hours) || 0;
      return `<p class="muted sm">یک لینک یک‌بارمصرف ساخته می‌شود${hours ? ` که ${esc(num(hours))} ساعت اعتبار دارد` : ""}. هر کس آن را در همین ربات باز کند و بپذیرد صاحب سرویس می‌شود و سرویس از فهرست شما برداشته می‌شود. تمدید خودکار سرویس خاموش می‌شود.</p>
        <button type="button" class="btn block" data-action="service-transfer-make" data-id="${id}">${icon("link", 18)}ساخت لینک انتقال</button>`;
    }
    const link = safeTelegramLink(result.link);
    if (!link) return errorHtml("لینک انتقال ساخته نشد؛ دوباره تلاش کنید.");
    return `<p class="muted sm">این لینک را فقط برای کسی بفرستید که سرویس را به او می‌دهید. تا پذیرفته نشده، از صفحهٔ سرویس لغوش می‌کنید.</p>
      <div class="link-box" dir="ltr">${icon("link", 16)}<span>${esc(link)}</span></div>
      <button type="button" class="btn block" data-action="transfer-copy" data-id="${id}">${icon("copy", 18)}کپی لینک</button>
      <button type="button" class="btn ghost block" data-action="transfer-share" data-id="${id}">${icon("share", 18)}ارسال در تلگرام</button>`;
  }

  /** Only a t.me link to a bot start goes on screen or into a share. */
  function safeTelegramLink(raw) {
    const text = String(raw || "");
    return /^https:\/\/t\.me\/[A-Za-z0-9_]{3,64}\?start=[A-Za-z0-9_-]{1,64}$/.test(text) ? text : "";
  }

  function serviceImportFormHtml() {
    return `<form class="code-form" data-form="service-import">
      <p class="muted sm">لینک اشتراک سرویسی را که بیرون از ربات گرفته‌اید وارد کنید. فقط سرویس‌های همین فروشگاه که به حساب دیگری وصل نیستند اضافه می‌شوند.</p>
      <label class="form-field"><span>لینک اشتراک</span>
        <input type="url" name="link" maxlength="2048" autocomplete="off" spellcheck="false" dir="ltr" inputmode="url" placeholder="https://…" required></label>
      <button type="submit" class="btn block">${icon("plus", 18)}افزودن سرویس</button>
    </form>`;
  }

  function serviceDetailHtml(s, features) {
    const id = Number(s.id) || 0;
    return `<header class="view-head">
        <div>${s.display_name
          ? `<span class="muted sm" dir="ltr">${esc(s.username || "—")}</span><h1 dir="auto">${esc(s.display_name)}</h1>`
          : `<span class="muted sm">جزئیات سرویس</span><h1 dir="ltr">${esc(s.username || "—")}</h1>`}</div>
        <button type="button" class="icon-btn" data-action="refresh-service" data-id="${id}" aria-label="به‌روزرسانی اطلاعات از پنل">${icon("refresh")}</button>
      </header>
      ${adminHoldNoticeHtml(s)}
      ${freezeNoticeHtml(s)}
      ${serviceUsageHtml(s)}
      ${serviceLinkHtml(s, features)}
      ${serviceActionsHtml(s, features)}`;
  }

  function priceHtml(quote) {
    return root.PGClockCatalogPrice.renderPrice(quote, money, esc);
  }

  function planMetaText(p) {
    const days = p.days ? `${num(p.days)} روز` : "نامحدود";
    const gb = p.gb == null || p.gb === "" ? "حجم نامحدود" : `${num(p.gb)} گیگ`;
    return `${days}، ${gb}${deviceMetaText(p.devices)}${p.starts_on_connect === true ? "، شروع از اولین اتصال" : ""}`;
  }

  /** The plan's device limit: null leaves it to the panel (nothing shown), 0 is unlimited. */
  function deviceMetaText(devices) {
    if (typeof devices !== "number" || !Number.isInteger(devices) || devices < 0) return "";
    return devices === 0 ? "، دستگاه نامحدود" : `، ${num(devices)} دستگاه`;
  }

  /** ``customOffers`` (the server's ``custom_plans``) add each «پلن دلخواه» after the catalog plans. */
  function planOptionsHtml(plans, selectedId, customOffers) {
    const offers = customOffers || [];
    if ((!plans || !plans.length) && !offers.length) return emptyHtml("پلنی برای خرید فعال نیست.");
    return `<div class="plan-list" role="radiogroup" aria-label="پلن‌ها">${plans.map((p) => {
      const id = Number(p.id) || 0;
      const checked = id === Number(selectedId);
      return `<label class="plan-option${checked ? " is-selected" : ""}">
        <input type="radio" name="plan" value="${id}" data-action="select-plan" data-id="${id}"${checked ? " checked" : ""}>
        <span class="plan-meta"><strong>${esc(p.name)}</strong>${p.is_trial ? badge("تست", "ok") : ""}<span class="muted sm">${esc(planMetaText(p))}</span>${p.description ? `<span class="muted sm pre-line">${esc(p.description)}</span>` : ""}</span>
        <span class="plan-price">${priceHtml(p)}</span>
      </label>`;
    }).join("")}${offers.map((o) => customPlanOptionHtml(o, selectedId === customKey(o))).join("")}</div>`;
  }

  /* ---------- custom plan (پلن دلخواه) ---------- */

  /** The radio value of a custom offer: the shop's own, or a category's. */
  function customKey(offer) {
    const category = Number(offer && offer.category_id) || 0;
    return category ? "custom-" + category : "custom";
  }

  function isCustomKey(value) {
    return /^custom(-[1-9]\d{0,9})?$/.test(String(value));
  }
  const CUSTOM_FIELDS = { gb: ["حجم", "گیگ"], days: ["مدت", "روز"] };

  function customRangeText(offer) {
    return `${num(offer.min_gb)} تا ${num(offer.max_gb)} گیگ، ${num(offer.min_days)} تا ${num(offer.max_days)} روز`;
  }

  function customPlanOptionHtml(offer, checked) {
    const key = customKey(offer);
    return `<label class="plan-option${checked ? " is-selected" : ""}">
        <input type="radio" name="plan" value="${key}" data-action="select-plan" data-id="${key}"${checked ? " checked" : ""}>
        <span class="plan-meta"><strong>${esc(offer.name || "پلن دلخواه")}</strong><span class="muted sm">حجم و مدت را خودتان انتخاب کنید: ${esc(customRangeText(offer))}</span></span>
      </label>`;
  }

  /** Whole number in [min, max], or null; accepts Persian and Arabic digits. */
  function customSizeValue(raw, min, max) {
    const value = core.parseAmount(raw);
    return value !== null && value >= Number(min) && value <= Number(max) ? value : null;
  }

  function customFieldRange(offer, field) {
    return field === "gb" ? [offer.min_gb, offer.max_gb] : [offer.min_days, offer.max_days];
  }

  /** The bot's own wording for a volume or length outside the shop's range. */
  function customRangeError(offer, field) {
    const [min, max] = customFieldRange(offer, field);
    return `${CUSTOM_FIELDS[field][0]} باید بین ${num(min)} تا ${num(max)} باشد`;
  }

  /** The draft moved by ``step`` and kept inside the offer's range. */
  function stepCustomSize(offer, draft, field, step) {
    const [min, max] = customFieldRange(offer, field);
    const current = Number(draft[field]) || Number(min);
    return { ...draft, [field]: Math.min(Number(max), Math.max(Number(min), current + step)) };
  }

  function customStepperHtml(field, value, min, max) {
    const [label, unit] = CUSTOM_FIELDS[field];
    const id = "custom-" + field;
    return `<div class="form-field"><label class="muted sm" for="${id}">${label} (${esc(num(min))} تا ${esc(num(max))} ${unit})</label>
        <span class="stepper">
          <button type="button" class="icon-btn" data-action="custom-step" data-field="${field}" data-step="-1" aria-label="کم کردن ${label}">−</button>
          <input type="text" id="${id}" name="${field}" data-input="custom-size" data-field="${field}" inputmode="numeric" autocomplete="off" dir="ltr" maxlength="7" value="${esc(num(value))}">
          <button type="button" class="icon-btn" data-action="custom-step" data-field="${field}" data-step="1" aria-label="افزودن ${label}">+</button>
        </span></div>`;
  }

  function customQuoteHtml(quote) {
    if (!quote || quote.status === "loading") return `<span class="muted">در حال محاسبه…</span>`;
    if (quote.status === "error") return `<span class="inline-error">${esc(quote.error || "محاسبهٔ قیمت ناموفق بود")}</span>`;
    return priceHtml(quote.data);
  }

  /** The volume/length form; ``draft`` is ``{gb, days, quote}`` with ``quote.status`` loading, ready or error. */
  /** Whether the quoted price is known and the wallet covers it: the submit button is enabled only then. */
  function customPayState(quote, wallet) {
    const ready = !!(quote && quote.status === "ready");
    const enough = ready && (Number(quote.data.price) || 0) <= (Number(wallet) || 0);
    return { ready, enough };
  }

  function customLowBalanceHtml(quote, wallet, features) {
    const pay = customPayState(quote, wallet);
    return pay.ready && !pay.enough ? lowBalanceHtml(features) : "";
  }

  function customPlanFormHtml(offer, draft, wallet, features, options) {
    const f = features || {};
    const quote = draft.quote;
    const { enough } = customPayState(quote, wallet);
    const showCode = f.gift !== false && (options || {}).discountCode !== false;
    return `<form class="card code-form" data-form="custom-plan" aria-label="پلن دلخواه">
      ${customStepperHtml("gb", draft.gb, offer.min_gb, offer.max_gb)}
      ${customStepperHtml("days", draft.days, offer.min_days, offer.max_days)}
      <div class="sum-row"><span class="muted">موجودی کیف پول</span><span>${esc(money(wallet))}</span></div>
      <div class="sum-row is-total"><span>قابل پرداخت</span><span id="custom-quote">${customQuoteHtml(quote)}</span></div>
      ${showCode ? `<label class="form-field"><span class="muted sm">کد تخفیف (اختیاری)</span>
        <input type="text" name="code" maxlength="64" autocomplete="off" dir="ltr" autocapitalize="characters"></label>` : ""}
      <div id="custom-low">${customLowBalanceHtml(quote, wallet, f)}</div>
      <button type="submit" class="btn block" id="custom-submit"${enough ? "" : " disabled"}>${icon("next", 18)}ادامه خرید</button>
    </form>`;
  }

  /** The unpaid custom order: what was chosen, any code, then pay, take free (staff) or go back. */
  function customCheckoutHtml(checkout, offer, wallet, options) {
    const enough = Number(checkout.amount) <= (Number(wallet) || 0);
    const discount = Number(checkout.discount) || 0;
    return `<section class="card" aria-label="خلاصهٔ سفارش پلن دلخواه">
      <div class="sum-row"><span class="muted">پلن</span><strong>${esc((offer && offer.name) || "پلن دلخواه")}</strong></div>
      <div class="sum-row"><span class="muted">حجم</span><span>${esc(num(checkout.gb))} گیگ</span></div>
      <div class="sum-row"><span class="muted">مدت</span><span>${esc(num(checkout.days))} روز</span></div>
      ${discount ? `<div class="sum-row"><span class="muted">قیمت</span><s>${esc(money(checkout.original_amount))}</s></div>
      <div class="sum-row"><span class="muted">تخفیف <bdi dir="ltr">${esc(checkout.code)}</bdi></span><span class="is-plus tx-amt"><span aria-hidden="true">−</span><bdi>${esc(money(discount))}</bdi></span></div>` : ""}
      <div class="sum-row is-total"><span>مبلغ</span><span>${esc(money(checkout.amount))}</span></div>
      ${checkoutExtrasHtml(options)}
      ${enough ? "" : lowBalanceHtml()}
      <div class="btn-col">
        <button type="button" class="btn block" data-action="checkout-pay"${enough ? "" : " disabled"}>${icon("check", 18)}تأیید و پرداخت از کیف پول</button>
        ${options && options.staffFree ? '<button type="button" class="btn ghost block" data-action="custom-free">' + icon("gift", 18) + 'دریافت رایگان (مدیر)</button>' : ""}
        <button type="button" class="btn block is-danger" data-action="checkout-cancel">${icon("close", 18)}لغو سفارش و تغییر حجم یا مدت</button>
      </div>
    </section>`;
  }

  function lowBalanceHtml(features) {
    return `<p class="inline-error">موجودی کیف پول کافی نیست.</p>${(features || {}).topup === false ? ""
      : '<button type="button" class="btn ghost block" data-action="topup">' + icon("plus", 18) + 'شارژ کیف پول</button>'}`;
  }

  const SERVICE_NAME_RE = /^[a-z][a-z0-9_]{2,19}$/;
  const SERVICE_NAME_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789";

  /** Lower-cased name, or "" when it breaks the rules (3–20 of a-z 0-9 _, starting with a letter). */
  function validServiceName(value) {
    const name = String(value || "").trim().replace(/^@/, "").toLowerCase();
    return SERVICE_NAME_RE.test(name) ? name : "";
  }

  /** «🎲 تصادفی»: a letter, then seven letters or digits. ``rand`` returns [0, 1). */
  function randomServiceName(rand) {
    const pick = (chars) => chars[Math.floor(rand() * chars.length) % chars.length];
    let name = pick(SERVICE_NAME_CHARS.slice(0, 26));
    for (let i = 0; i < 7; i += 1) name += pick(SERVICE_NAME_CHARS);
    return name;
  }

  function serviceNameFieldHtml(value) {
    return `<label class="form-field"><span class="muted sm">نام سرویس (الزامی)</span>
        <span class="code-line"><input type="text" name="service_name" data-input="service-name" maxlength="20"
          autocomplete="off" autocapitalize="none" spellcheck="false" dir="ltr" value="${esc(value || "")}"
          aria-describedby="service-name-hint">
        <button type="button" class="btn ghost" data-action="random-service-name">${icon("refresh", 18)}تصادفی</button></span>
        <span class="muted sm" id="service-name-hint">حروف انگلیسی کوچک، عدد و _ ؛ ۳ تا ۲۰ نویسه و با یک حرف شروع شود.</span></label>`;
  }

  /** ``options``: ``nameRequired`` shows the name field, ``staffFree`` the free button for shop staff. */
  function checkoutExtrasHtml(options) {
    return options && options.nameRequired ? serviceNameFieldHtml(options.name) : "";
  }

  function staffFreeButtonHtml(plan, options) {
    return options && options.staffFree
      ? `<button type="button" class="btn ghost block" data-action="buy-free" data-id="${Number(plan.id) || 0}">${icon("gift", 18)}دریافت رایگان (مدیر)</button>`
      : "";
  }

  /**
   * ``features`` (from the app) hides the code field and top-up button where a shop has not opened them;
   * ``options.discountCode === false`` hides the code field where the shop turned codes off.
   */
  function checkoutHtml(plan, wallet, features, options) {
    if (!plan) return `<section class="card"><p class="muted">یک پلن را انتخاب کنید.</p></section>`;
    const f = features || {};
    const showCode = !plan.is_trial && f.gift !== false && (options || {}).discountCode !== false;
    const price = Number(plan.price) || 0;
    const enough = price <= (Number(wallet) || 0);
    return `<section class="card" aria-label="خلاصهٔ سفارش">
      <div class="sum-row"><span class="muted">پلن</span><span>${esc(plan.name)}</span></div>
      <div class="sum-row"><span class="muted">موجودی کیف پول</span><span>${esc(money(wallet))}</span></div>
      <div class="sum-row is-total"><span>قابل پرداخت</span><span>${priceHtml(plan)}</span></div>
      ${showCode ? `<form class="code-form" data-form="discount">
        <label class="form-field"><span class="muted sm">کد تخفیف (اختیاری)</span>
          <span class="code-line"><input type="text" name="code" maxlength="64" autocomplete="off" dir="ltr" autocapitalize="characters">
          <button type="submit" class="btn ghost">${icon("tag", 18)}اعمال</button></span></label>
      </form>` : ""}
      ${checkoutExtrasHtml(options)}
      ${enough ? "" : lowBalanceHtml(f)}
      <button type="button" class="btn block" data-action="buy" data-id="${Number(plan.id) || 0}"${enough ? "" : " disabled"}>${icon("shop", 18)}${plan.is_trial ? "ادامه دریافت تست" : "ادامه پرداخت"}</button>
      ${staffFreeButtonHtml(plan, options)}
    </section>`;
  }

  function buyConfirmHtml(plan) {
    if (!plan) return emptyHtml("پلن انتخاب نشده است.");
    const pid = Number(plan.id) || 0;
    const confirmLabel = plan.is_trial ? "تأیید و دریافت سرویس تست" : "تأیید و پرداخت از کیف پول";
    return `<div class="sum-row"><span class="muted">پلن</span><strong>${esc(plan.name)}</strong></div>
      <div class="sum-row is-total"><span>مبلغ</span><span>${priceHtml(plan)}</span></div>
      <p class="sm">${esc(planMetaText(plan))}</p>
      <div class="btn-col">
        <button type="button" class="btn block" data-action="confirm-buy" data-id="${pid}">${icon("check", 18)}${esc(confirmLabel)}</button>
        <button type="button" class="btn block ghost" data-action="close-sheet">${icon("close", 18)}انصراف</button>
      </div>`;
  }

  function discountedCheckoutHtml(checkout, plan, wallet, options) {
    const enough = Number(checkout.amount) <= (Number(wallet) || 0);
    return `<section class="card" aria-label="خلاصهٔ سفارش با تخفیف">
      <div class="sum-row"><span class="muted">پلن</span><strong>${esc(plan ? plan.name : "")}</strong></div>
      <div class="sum-row"><span class="muted">قیمت</span><s>${esc(money(checkout.original_amount))}</s></div>
      <div class="sum-row"><span class="muted">تخفیف <bdi dir="ltr">${esc(checkout.code)}</bdi></span><span class="is-plus tx-amt"><span aria-hidden="true">−</span><bdi>${esc(money(checkout.discount))}</bdi></span></div>
      <div class="sum-row is-total"><span>مبلغ</span><span>${esc(money(checkout.amount))}</span></div>
      ${checkoutExtrasHtml(options)}
      ${enough ? "" : lowBalanceHtml()}
      <div class="btn-col">
        <button type="button" class="btn block" data-action="checkout-pay"${enough ? "" : " disabled"}>${icon("check", 18)}تأیید و پرداخت از کیف پول</button>
        <button type="button" class="btn block ghost" data-action="checkout-cancel">${icon("close", 18)}حذف کد و انصراف</button>
      </div>
    </section>`;
  }

  function giftFormHtml() {
    return `<form class="code-form" data-form="gift">
      <label class="form-field"><span>کد هدیه</span>
        <input type="text" name="code" maxlength="64" autocomplete="off" dir="ltr" autocapitalize="characters"></label>
      <button type="submit" class="btn block">${icon("check", 18)}ثبت کد و شارژ کیف پول</button>
    </form>`;
  }

  // How a plan compares to the service's own plan, as the bot labels it.
  const RENEWAL_RELATIONS = { current: ["پلن فعلی", "ok"], upgrade: ["ارتقا", ""], downgrade: ["تنزل", "warn"] };
  const OTHER_CATEGORY = "none";

  function renewPlanButton(p, serviceId) {
    const relation = RENEWAL_RELATIONS[p.relation];
    return `<button type="button" class="plan-option" data-action="preview-renew" data-id="${Number(serviceId) || 0}" data-plan="${Number(p.id) || 0}">
        <span class="plan-meta"><strong>${esc(p.name)}</strong>${relation ? badge(relation[0], relation[1]) : ""}<span class="muted sm">${esc(planMetaText(p))}</span>${p.description ? `<span class="muted sm pre-line">${esc(p.description)}</span>` : ""}</span>
        <span class="plan-price">${priceHtml(p)}</span>
      </button>`;
  }

  function renewPlansHtml(plans, serviceId) {
    const list = (plans || []).filter((p) => !p.is_trial);
    if (!list.length) return emptyHtml("پلنی برای تمدید فعال نیست.");
    return `<p class="muted sm">پلن تمدید را انتخاب کنید؛ پیش از پرداخت، نتیجه را می‌بینید.</p>
      <div class="plan-list">${list.map((p) => renewPlanButton(p, serviceId)).join("")}</div>`;
  }

  function renewCategoryButton(serviceId, key, name, count, description) {
    return `<button type="button" class="plan-option" data-action="renew-category" data-id="${Number(serviceId) || 0}" data-cat="${esc(key)}">
        <span class="plan-meta"><strong>${esc(name)}</strong><span class="muted sm">${esc(num(count))} پلن</span>${description ? `<span class="muted sm pre-line">${esc(description)}</span>` : ""}</span>
      </button>`;
  }

  /** The plan that fits the customer's real usage, above the list; nothing when the server has no suggestion. */
  function renewSuggestionHtml(suggestion, serviceId) {
    if (!suggestion || !suggestion.plan) return "";
    return `<p class="sm">${esc(suggestion.reason)}</p><div class="plan-list">${renewPlanButton(suggestion.plan, serviceId)}</div>`;
  }

  /** The service's own plan first, then the shop's categories (and «سایر»), like the bot. */
  function renewChoicesHtml(data, serviceId) {
    const d = data || {};
    if (d.unavailable) return emptyHtml(d.unavailable);
    const suggested = renewSuggestionHtml(d.suggestion, serviceId);
    if (!d.grouped) return suggested + renewPlansHtml(d.plans, serviceId);
    const categories = (d.categories || []).filter((c) => (c.plans || []).length);
    const other = d.other || [];
    if (!d.current && !categories.length && !other.length) return emptyHtml("پلنی برای تمدید فعال نیست.");
    const buttons = categories.map((c) => renewCategoryButton(serviceId, String(Number(c.id) || 0), c.name, c.plans.length, c.description));
    if (other.length) buttons.push(renewCategoryButton(serviceId, OTHER_CATEGORY, "سایر", other.length));
    return `${suggested}<p class="muted sm">پلن فعلی را تمدید کنید یا از دسته‌ها پلن دیگری انتخاب کنید؛ پیش از پرداخت، نتیجه را می‌بینید.</p>
      ${d.current ? `<div class="plan-list">${renewPlanButton(d.current, serviceId)}</div>` : ""}
      <div class="plan-list">${buttons.join("")}</div>`;
  }

  /** One category's plans; «سایر» is the plans without a category. Null when the key is unknown. */
  function renewCategoryHtml(data, serviceId, key) {
    const d = data || {};
    const category = key === OTHER_CATEGORY
      ? { name: "سایر", plans: d.other || [] }
      : (d.categories || []).find((c) => String(Number(c.id) || 0) === String(key));
    if (!category || !(category.plans || []).length) return null;
    return `<p><strong>${esc(category.name)}</strong></p>
      ${category.description ? `<p class="muted sm pre-line">${esc(category.description)}</p>` : ""}
      <div class="plan-list">${category.plans.map((p) => renewPlanButton(p, serviceId)).join("")}</div>
      <button type="button" class="btn ghost block" data-action="renew-groups" data-id="${Number(serviceId) || 0}">${icon("back", 18)}بازگشت به دسته‌ها</button>`;
  }

  function renewPreviewHtml(preview, serviceId, planId) {
    const sid = Number(serviceId) || 0;
    const pid = Number(planId) || 0;
    return `<div class="sum-row"><span class="muted">پلن</span><strong>${esc(preview.plan_name)}</strong></div>
      <div class="sum-row is-total"><span>مبلغ</span><span>${priceHtml(preview)}</span></div>
      ${(preview.warnings || []).map((line) => `<p class="inline-error" role="alert">${esc(line)}</p>`).join("")}
      ${(preview.lines || []).map((line) => `<p class="sm">${esc(line)}</p>`).join("")}
      ${preview.notice ? `<p class="muted sm">${esc(preview.notice)}</p>` : ""}
      <div class="btn-col">
        <button type="button" class="btn block" data-action="confirm-renew" data-id="${sid}" data-plan="${pid}">${icon("check", 18)}تأیید و پرداخت از کیف پول</button>
        <button type="button" class="btn ghost block" data-action="renew" data-id="${sid}">${icon("refresh", 18)}انتخاب پلن دیگر</button>
      </div>`;
  }

  function addonPacksHtml(packs, serviceId) {
    if (!packs || !packs.length) return emptyHtml("بسته‌ای برای خرید فعال نیست.");
    const sid = Number(serviceId) || 0;
    return `<p class="muted sm">بسته را انتخاب کنید؛ پیش از پرداخت، نتیجه را می‌بینید.</p>
      <div class="plan-list">${packs.map((p) => `<button type="button" class="plan-option" data-action="preview-addon" data-id="${sid}" data-pack="${Number(p.id) || 0}">
        <span class="plan-meta"><strong>${esc(p.name)}</strong><span class="muted sm"><bdi>+${esc(faDigits(p.amount_label))}</bdi></span>${p.description ? `<span class="muted sm">${esc(p.description)}</span>` : ""}</span>
        <span class="plan-price">${priceHtml(p)}</span>
      </button>`).join("")}</div>`;
  }

  function addonPreviewHtml(preview, serviceId, packId, kind) {
    const sid = Number(serviceId) || 0;
    const pid = Number(packId) || 0;
    const k = kind === "duration" ? "duration" : "volume";
    return `<div class="sum-row"><span class="muted">بسته</span><strong>${esc(preview.pack_name)}</strong></div>
      <div class="sum-row"><span class="muted">افزایش</span><span><bdi>+${esc(faDigits(preview.amount_label))}</bdi></span></div>
      <div class="sum-row is-total"><span>مبلغ</span><span>${priceHtml(preview)}</span></div>
      ${(preview.lines || []).map((line) => `<p class="sm">${esc(line)}</p>`).join("")}
      ${(preview.warnings || []).map((line) => `<p class="inline-error">${esc(line)}</p>`).join("")}
      ${preview.notice ? `<p class="muted sm">${esc(preview.notice)}</p>` : ""}
      <div class="btn-col">
        <button type="button" class="btn block" data-action="confirm-addon" data-id="${sid}" data-pack="${pid}">${icon("check", 18)}تأیید و پرداخت از کیف پول</button>
        <button type="button" class="btn ghost block" data-action="addons" data-id="${sid}" data-kind="${esc(k)}">${icon("swap", 18)}انتخاب بسته دیگر</button>
      </div>`;
  }

  function automationHtml(data, serviceId) {
    const sid = Number(serviceId) || 0;
    const actions = (data && data.actions) || [];
    return `<p class="muted sm">با روشن کردن هر گزینه، خرید تکرارشونده با قیمت فعلی از کیف پول انجام می‌شود. بستهٔ زمان یا حجم برای مورد تمام‌شده اولویت دارد؛ در غیر این صورت تمدید کامل انجام می‌شود.</p>
      ${data && data.needs_review ? `<p class="inline-error">سفارش #${num(data.pending_order_id)} نیاز به بررسی پشتیبانی دارد؛ اجرای خودکار متوقف است.</p>` : ""}
      ${actions.map((a) => `<form class="auto-form" data-form="automation" data-id="${sid}" data-auto-action="${esc(a.action)}">
        <label class="check-row"><input type="checkbox" name="enabled"${a.enabled ? " checked" : ""}><span>${esc(a.label)}</span></label>
        ${pickList("choice_id", `انتخاب پلن یا بسته برای ${a.label}`, (a.choices || []).map((c) =>
          ({ value: Number(c.id) || 0, label: `${c.name} — ${money(c.price)}`, on: Number(c.id) === Number(a.choice_id) })))}
        ${a.unavailable ? '<p class="inline-error">گزینهٔ قبلی حذف یا غیرفعال شده؛ پلن یا بستهٔ جدید انتخاب کنید.</p>' : ""}
        <button type="submit" class="btn sm">${icon("save", 18)}ذخیره</button>
      </form>`).join("")}`;
  }

  function cancellationQuoteHtml(offer) {
    if (offer.refund === "none") return '<p class="sm">این فروشگاه برای لغو سرویس مبلغی برنمی‌گرداند.</p>';
    const q = offer.quote;
    if (!q) return '<p class="muted sm">پنل الان پاسخ نداد؛ مبلغ برگشتی را ادمین تعیین می‌کند.</p>';
    const lines = [`<p class="sm">مبلغ برگشتی تقریبی: <strong>${esc(money(q.amount))}</strong></p>`];
    if (offer.refund === "remaining") {
      lines.push(`<p class="muted sm">بر اساس ${esc(num(q.remaining_percent))}٪ باقی‌مانده از ${esc(money(q.paid_amount))} پرداختی دورهٔ فعلی</p>`);
    }
    if (Number(offer.fee_percent) > 0) lines.push(`<p class="muted sm">کارمزد لغو (${esc(num(offer.fee_percent))}٪) کم شده است.</p>`);
    if (!offer.auto) lines.push('<p class="muted sm">مبلغ نهایی را ادمین تعیین می‌کند.</p>');
    return lines.join("");
  }

  const CANCEL_AUTO_NOTE = "با ثبت، سرویس همان لحظه غیرفعال و مبلغ به کیف پول برمی‌گردد. این کار برگشت‌پذیر نیست.";
  const CANCEL_MANUAL_NOTE = "پس از ثبت، ادمین درخواست را بررسی می‌کند و تا آن موقع سرویس فعال می‌ماند.";

  // ``offer`` comes from the server's cancellation settings; without it the old rule applies.
  function cancellationHtml(row, serviceId, offer) {
    const sid = Number(serviceId) || 0;
    const canRequest = offer ? Boolean(offer.can_request) : !row || ["rejected", "withdrawn"].includes(row.status);
    const auto = Boolean(offer && offer.auto);
    const statusHtml = row ? `<div class="card inset"><strong>${esc(row.label)}</strong>
        ${row.refund_amount == null ? "" : `<p class="sm">اعتبار برگشتی: ${esc(money(row.refund_amount))}</p>`}
        ${row.operator_note ? `<p class="sm pre-line">${esc(row.operator_note)}</p>` : ""}</div>` : "";
    const blocked = offer && !canRequest && !row ? `<p class="muted sm">${esc(offer.blocked_reason || "")}</p>` : "";
    const form = canRequest ? `${offer ? `<div class="card inset">${cancellationQuoteHtml(offer)}</div>` : ""}
      <p class="muted sm">${auto ? CANCEL_AUTO_NOTE : CANCEL_MANUAL_NOTE}</p>
      <form data-form="cancellation" data-id="${sid}" data-auto="${auto ? "1" : "0"}">
        <label class="form-field"><span>دلیل لغو</span><textarea name="reason" rows="3" maxlength="1000" required></textarea></label>
        <button type="submit" class="btn block is-danger">${icon("close", 18)}${auto ? "لغو سرویس" : "ثبت درخواست لغو"}</button>
      </form>` : "";
    return `${statusHtml}${blocked}${form}`;
  }

  const RESERVATION_NOTE = "پلنی را انتخاب کنید که بعد از تمام شدن حجم یا زمان این سرویس، یک بار خودکار فعال شود. مبلغ همین حالا از کیف پول پرداخت می‌شود و تا پیش از فعال شدن، با لغو رزرو برمی‌گردد.";

  // ``data`` is the server's sheet: the open reservation, why none can be made, or the plans to choose from.
  function reservationHtml(data, serviceId) {
    const sid = Number(serviceId) || 0;
    const d = data || {};
    if (!d.offered) return emptyHtml(d.message || "رزرو بسته برای این سرویس فعال نیست.");
    const r = d.reservation;
    if (r) {
      const warning = r.other_category ? `<p class="muted sm">${esc(d.other_category_warning || "")}</p>` : "";
      const cancel = r.can_cancel ? `<form data-form="reservation-cancel" data-id="${sid}">
          <button type="submit" class="btn block is-danger">${icon("close", 18)}لغو رزرو و برگشت مبلغ</button>
        </form>` : "";
      return `<div class="card inset"><strong>${esc(r.plan_name)}</strong>
          <p class="sm">مبلغ پرداخت‌شده: ${esc(money(r.amount))}</p>
          <p class="muted sm">${esc(r.status_label)}</p>${warning}</div>${cancel}`;
    }
    if (d.blocked_reason) {
      return `<p class="inline-error">${esc(d.blocked_reason)}</p>
        <button type="button" class="btn ghost block" data-action="automation" data-id="${sid}">${icon("auto", 18)}تمدید خودکار</button>`;
    }
    const plans = Array.isArray(d.plans) ? d.plans : [];
    if (!plans.length) return emptyHtml("پلنی برای رزرو این سرویس در دسترس نیست.");
    return `<p class="muted sm">${esc(RESERVATION_NOTE)}</p>
      <section class="card list-card" aria-label="پلن‌های قابل رزرو">${plans.map((p) => `<button type="button" class="list-row" data-action="reservation-pick" data-id="${sid}" data-plan="${Number(p.id) || 0}">
        <span class="list-row-label">${esc(p.name)}<span class="muted sm">${esc(money(p.price))}${p.other_category ? " · دستهٔ دیگر" : ""}</span></span>${icon("chevron", 16)}
      </button>`).join("")}</section>`;
  }

  // The confirm step for one plan of the sheet; the form carries the price shown so a change is refused.
  function reservationConfirmHtml(data, serviceId, planId) {
    const sid = Number(serviceId) || 0;
    const d = data || {};
    const plan = (Array.isArray(d.plans) ? d.plans : []).find((p) => Number(p.id) === Number(planId));
    if (!plan) return errorHtml("این پلن برای رزرو در دسترس نیست.");
    const pid = Number(plan.id) || 0;
    const price = Math.max(Number(plan.price) || 0, 0);
    const warning = plan.other_category ? `<p class="sm" role="alert">${esc(d.other_category_warning || "")}</p>` : "";
    return `<div class="card inset"><strong>${esc(plan.name)}</strong>
        <p class="sm">مبلغ: ${esc(money(price))} (همین حالا از کیف پول)</p>
        <p class="muted sm">موجودی کیف پول: ${esc(money(Math.max(Number(d.wallet) || 0, 0)))}</p></div>
      ${warning}
      <p class="muted sm">با تمام شدن حجم یا زمان سرویس، این پلن یک بار خودکار فعال می‌شود.</p>
      <form data-form="reservation" data-id="${sid}" data-plan="${pid}" data-price="${price}">
        <button type="submit" class="btn block">${icon("check", 18)}پرداخت و رزرو</button>
      </form>
      <button type="button" class="btn ghost block" data-action="reservation" data-id="${sid}">${icon("swap", 18)}انتخاب پلن دیگر</button>`;
  }

  const LINK_RESET_NOTE = "لینک فعلی همین لحظه از کار می‌افتد و همهٔ دستگاه‌هایی که با آن وصل‌اند قطع می‌شوند. لینک جدید را باید روی هر دستگاه دوباره وارد کنید.";

  // ``data`` is the server's offer: whether the change is open to this service and how many are left.
  function linkResetHtml(data, serviceId) {
    const sid = Number(serviceId) || 0;
    const offer = data || {};
    if (!offer.offered) return emptyHtml("تغییر لینک برای این سرویس فعال نیست.");
    const left = Math.max(Number(offer.left) || 0, 0);
    const note = `<p class="sm" role="alert">${esc(LINK_RESET_NOTE)}</p>`;
    if (!left) return `${note}<p class="muted sm">سقف تغییر لینک این سرویس در ۳۰ روز گذشته پر شده است.</p>`;
    return `${note}
      <p class="muted sm">در ۳۰ روز گذشته ${esc(faDigits(left))} بار دیگر می‌توانید لینک این سرویس را عوض کنید.</p>
      <form data-form="link-reset" data-id="${sid}">
        <button type="submit" class="btn block is-danger">${icon("link", 18)}تغییر لینک اشتراک</button>
      </form>`;
  }

  // ``data`` is the server's offer: the gift and the cooldown, or that the service is not offered it.
  function emergencyHtml(data, serviceId) {
    const sid = Number(serviceId) || 0;
    const offer = data || {};
    if (!offer.offered) return emptyHtml("سرویس اضطراری برای این سرویس فعال نیست.");
    const price = Number(offer.price) || 0;
    const cost = price > 0 ? `هزینه: ${esc(money(price))}، هنگام تأیید از کیف پول.` : "رایگان.";
    return `<p class="sm">اگر حجم یا زمان این سرویس تمام شده، ${esc(faDigits(Number(offer.gb) || 0))} گیگ و ${esc(faDigits(Number(offer.hours) || 0))} ساعت می‌گیرید تا بتوانید تمدید کنید. ${cost}</p>
      <p class="muted sm">هر سرویس هر ${esc(faDigits(Number(offer.cooldown_days) || 0))} روز فقط یک بار سرویس اضطراری می‌گیرد.</p>
      <form data-form="emergency" data-id="${sid}">
        <button type="submit" class="btn block">${icon("timer", 18)}درخواست سرویس اضطراری</button>
      </form>`;
  }

  function emergencyResultHtml(result) {
    if (result && result.status === "applied") return '<p class="sm">سرویس اضطراری فعال شد.</p>';
    return '<p class="sm">درخواست ثبت شد؛ بعد از تأیید پشتیبانی در ربات خبر می‌دهیم.</p>';
  }

  // After the change: the new link when the panel answered, otherwise a note to check back.
  function linkResetResultHtml(result, serviceId) {
    const sid = Number(serviceId) || 0;
    const url = result && result.status === "done" ? core.safeUrl(result.subscription_url) : "";
    if (url) {
      return `<p class="sm">لینک اشتراک عوض شد و لینک قبلی دیگر کار نمی‌کند.</p>
        <div class="link-box" dir="ltr">${icon("link", 16)}<span>${esc(url)}</span></div>
        <div class="btn-row"><button type="button" class="btn" data-action="copy-link" data-id="${sid}">${icon("copy", 18)}کپی لینک جدید</button></div>`;
    }
    return `<p class="sm">درخواست به سرور رسید ولی پاسخش هنوز نیامده. تا چند دقیقهٔ دیگر لینک جدید در جزئیات سرویس دیده می‌شود؛ لطفاً دوباره تلاش نکنید.</p>`;
  }

  function qrHtml(pngBase64) {
    const data = String(pngBase64 || "");
    if (!/^[A-Za-z0-9+/]+=*$/.test(data)) return errorHtml("ساخت QR ناموفق بود.");
    return `<div class="qr-frame"><img alt="QR کد لینک اشتراک" src="data:image/png;base64,${data}"></div>
      <p class="muted sm center">برای افزودن اشتراک، این کد را در برنامهٔ اتصال اسکن کنید.</p>`;
  }

  function activityHtml(rows) {
    if (!rows || !rows.length) return emptyHtml("هنوز تراکنشی ندارید.");
    return rows.map((a) => {
      const amount = Number(a.amount) || 0;
      const sign = amount > 0 ? "+" : amount < 0 ? "−" : "";
      const kind = amount < 0 ? "برداشت" : "واریز";
      return `<div class="tx-row">
        <span class="tx-meta"><span>${esc(faDigits(a.reason || "—"))}</span><span class="muted sm">${esc(core.formatDateTime(a.created_at))}</span></span>
        <span class="tx-amt${amount >= 0 ? " is-plus" : " is-minus"}"><span class="visually-hidden">${kind}</span><span aria-hidden="true">${sign}</span><bdi>${esc(money(Math.abs(amount)))}</bdi></span>
      </div>`;
    }).join("");
  }

  // Order states as a tone: done, failed, waiting on the customer; the rest (in progress) stay neutral.
  const ORDER_TONES = { delivered: "ok", rejected: "danger", cancelled: "danger", pending: "warn", awaiting_receipt: "warn" };

  /** The customer's orders, newest first; ``hasMore`` adds the button for the next older page. */
  function ordersHtml(items, hasMore) {
    if (!items || !items.length) return emptyHtml("هنوز سفارشی ثبت نکرده‌اید.");
    const rows = items.map((o) => {
      const title = [o.kind, o.plan_name].filter(Boolean).join("، ");
      const hint = o.delayed ? "بیش از معمول طول کشیده؛ اگر تا چند دقیقهٔ دیگر تحویل نشد، تیکت بزنید." : "";
      return `<div class="order-row">
        <span class="tx-meta"><strong>${esc(title || "سفارش")}</strong>
          <span class="muted sm"><bdi>#${esc(num(o.id))}</bdi>، ${esc(core.formatDateTime(o.created_at))}</span>
          ${hint ? `<span class="order-hint">${esc(hint)}</span>` : ""}</span>
        <span class="order-side"><bdi class="order-amt">${esc(money(o.amount))}</bdi>${badge(o.status_text, ORDER_TONES[o.status] || "")}</span>
      </div>`;
    }).join("");
    return `<section class="card list-card" aria-label="سفارش‌های من">${rows}</section>
      ${hasMore ? '<button type="button" class="btn ghost block" data-action="orders-more">' + icon("more", 18) + 'سفارش‌های قدیمی‌تر</button>' : ""}`;
  }

  /** ``features`` (from the app) hides the buttons of sections a shop's Mini App has not opened. */
  function walletCardHtml(customer, { actions, features } = {}) {
    const c = customer || {};
    const f = features || {};
    const loyaltyOn = !!c.loyalty_enabled;
    const buttons = [
      f.topup !== false ? `<button type="button" class="btn" data-action="topup">${icon("plus", 20)}شارژ کیف پول</button>` : "",
      actions
        ? (f.shop !== false ? `<button type="button" class="btn ghost" data-action="goto" data-view="shop">${icon("shop", 20)}خرید سرویس</button>` : "")
        : (f.gift !== false ? `<button type="button" class="btn ghost" data-action="gift-code">${icon("gift", 20)}کد هدیه</button>` : ""),
    ].join("");
    // The club is reached from the points line, so the card never needs a third button.
    const points = `${num(c.points)} امتیاز`;
    const pointsHtml = !loyaltyOn ? ""
      : f.club !== false
        ? `<button type="button" class="hero-sub hero-link" data-action="goto" data-view="club">${esc(points)} در باشگاه${icon("chevron", 16)}</button>`
        : `<p class="hero-sub">${esc(points)}</p>`;
    return heroHtml({
      label: "موجودی کیف پول",
      chip: c.wallet_pay_enabled ? "پرداخت فعال" : "فقط مشاهده",
      chipTone: c.wallet_pay_enabled ? "ok" : "",
      value: num(c.wallet),
      unit: core.currency(),
      subHtml: pointsHtml,
      footer: buttons ? `<div class="btn-row">${buttons}</div>` : "",
      aria: "کیف پول",
    });
  }

  const HERO_CHIP_TONES = new Set(["ok", "danger"]);

  /**
   * The card at the top of a home screen: a label with its state, the figure (with its unit beside it),
   * and the actions. ``chipTone`` is "ok", "danger" or neutral; ``subHtml`` and ``footer`` are trusted markup.
   */
  function heroHtml({ label, chip, chipTone, value, unit, sub, subHtml, footer, aria }) {
    const tone = HERO_CHIP_TONES.has(chipTone) ? ` is-${chipTone}` : "";
    return `<section class="hero-card" aria-label="${esc(aria || label)}">
      <div class="hero-head"><span>${esc(label)}</span>${chip ? `<span class="hero-chip${tone}">${esc(chip)}</span>` : ""}</div>
      <p class="hero-value"><bdi>${esc(value)}</bdi>${unit ? `<span class="hero-unit">${esc(unit)}</span>` : ""}</p>
      ${subHtml || (sub ? `<p class="hero-sub">${esc(sub)}</p>` : "")}
      ${footer || ""}
    </section>`;
  }

  const TOPUP_STATUS_TONES = { approved: "ok", rejected: "danger" };

  function topupFormHtml(options) {
    const methods = (options && options.methods) || [];
    if (!methods.length) {
      return emptyHtml(options && options.bot_only
        ? "شارژ کیف پول فعلاً فقط از داخل ربات ممکن است."
        : "روش شارژی فعال نیست.");
    }
    const presets = options.presets || [];
    return `<form class="topup-form" data-form="topup">
      <fieldset class="field-group"><legend>مبلغ شارژ</legend>
        <div class="chip-grid">${presets.map((n, i) => `<label class="chip"><input type="radio" name="preset" value="${Number(n) || 0}"${i === 0 ? " checked" : ""}><span><bdi>${esc(money(n))}</bdi></span></label>`).join("")}
          <label class="chip"><input type="radio" name="preset" value="custom"${presets.length ? "" : " checked"}><span>مبلغ دلخواه</span></label>
        </div>
        <label class="form-field"><span class="muted sm">مبلغ دلخواه (<bdi>${esc(money(options.min_amount))}</bdi> تا <bdi>${esc(money(options.max_amount))}</bdi>)</span>
          <input type="text" name="custom_amount" data-input="topup-custom" inputmode="numeric" autocomplete="off" dir="ltr" maxlength="16"></label>
      </fieldset>
      <fieldset class="field-group"><legend>روش پرداخت</legend>
        ${methods.map((m, i) => `<div class="method-option"><label class="method-pick">
          <input type="radio" name="method" value="${esc(m.key)}"${i === 0 ? " checked" : ""}>
          <span class="plan-meta"><strong>${esc(m.label)}</strong>${m.needs_receipt ? `<span class="muted sm">پس از واریز، ${RECEIPT_WANTS[m.receipt_mode] || RECEIPT_WANTS.photo} را بفرستید</span>` : '<span class="muted sm">پرداخت آنلاین و تأیید خودکار</span>'}</span></label>
          ${(m.choices || []).length ? pickList(`dest_${m.key}`, `مقصد ${m.label}`, m.choices.map((c, k) => ({ value: c.id, label: c.label, on: k === 0 }))) : ""}
        </div>`).join("")}
      </fieldset>
      ${options.bot_only ? '<p class="muted sm">روش «بزن به کارت» فقط از داخل ربات در دسترس است.</p>' : ""}
      <button type="submit" class="btn block">${icon("next", 18)}ادامه</button>
    </form>`;
  }

  function copyRow(label, value) {
    return `<div class="copy-row"><span class="muted sm">${esc(label)}</span>
      <div class="copy-line"><strong dir="ltr">${esc(value)}</strong>
      <button type="button" class="btn ghost sm" data-action="copy-value" data-value="${esc(value)}">${icon("copy", 18)}کپی</button></div></div>`;
  }

  const RECEIPT_WANTS = { photo: "تصویر رسید", any: "تصویر رسید یا متن آن", both: "تصویر رسید و متن آن" };

  /** ``mode``: photo, any (a photo, a text or both) or both (the photo and the text). */
  function receiptFormHtml(paymentId, mode) {
    const id = Number(paymentId) || 0;
    const wants = RECEIPT_WANTS[mode] ? mode : "photo";
    const textField = wants === "photo" ? "" : `<label class="form-field">${wants === "both" ? "متن رسید یا پیامک بانک" : "یا متن رسید / پیامک بانک"}
        <textarea name="receipt_text" rows="4" maxlength="1500" placeholder="مبلغ: ۲۵۰٬۰۰۰ تومان&#10;شماره پیگیری: ۱۲۳۴۵۶"></textarea></label>`;
    return `<form class="receipt-form" data-form="receipt" data-id="${id}" data-mode="${wants}">
      <label class="file-field"><span class="file-field-label">انتخاب تصویر رسید</span>
        <span class="muted sm">عکس JPG یا PNG، حداکثر ۸ مگابایت</span>
        <input type="file" name="receipt" class="visually-hidden" accept="image/jpeg,image/png,image/*" data-input="receipt-file"></label>
      ${textField}
      <button type="submit" class="btn block">${icon("send", 18)}ارسال رسید</button>
      <p class="muted sm">تصویر رسید برای شما در ربات هم فرستاده می‌شود. می‌توانید رسید را مستقیم در ربات هم بفرستید.</p>
    </form>`;
  }

  function topupPayHtml(t) {
    const rows = [`<div class="sum-row is-total"><span>مبلغ</span><span>${esc(money(t.atlas_total || t.amount))}</span></div>`];
    if (t.atlas_card) rows.push(copyRow("شمارهٔ کارت", t.atlas_card));
    if (t.method === "card") {
      rows.push(copyRow("شمارهٔ کارت", t.card_number || ""));
      if (t.card_holder) rows.push(`<p class="sm">به نام ${esc(t.card_holder)}</p>`);
    } else if (t.method === "gateway") {
      rows.push(`<p class="sm">پرداخت از طریق ${esc(t.gateway_name || "درگاه")}</p>`);
      if (t.gateway_link) rows.push(`<button type="button" class="btn block ghost" data-action="open-topup-link">${icon("external", 18)}ورود به ${esc(t.gateway_name || "درگاه")}</button>`);
    } else if (t.method === "crypto") {
      if (t.crypto_amount) rows.push(copyRow(`مقدار ${t.crypto_asset || ""}`, t.crypto_amount));
      rows.push(`<p class="sm">${esc(t.crypto_asset || "")}${t.crypto_network ? "، شبکهٔ " + esc(t.crypto_network) : ""}</p>`);
      rows.push(copyRow("آدرس کیف پول", t.crypto_address || ""));
      if (t.crypto_amount && t.crypto_quote_expires_at) {
        rows.push(`<p class="muted sm">این مقدار تا ${esc(core.formatDateTime(t.crypto_quote_expires_at))} معتبر است؛ بعد از آن رسید با نرخ جدید بررسی می‌شود.</p>`);
      }
    } else if (t.method === "psp") {
      rows.push(t.checkout_url
        ? '<button type="button" class="btn block" data-action="open-topup-link">' + icon("external", 18) + 'ورود به درگاه پرداخت</button>'
        : errorHtml("لینک درگاه آماده نشد؛ دوباره تلاش کنید."));
      if (t.atlas_receipt_url) rows.push('<button type="button" class="btn block ghost" data-action="atlas-receipt">' + icon("receipt", 18) + 'ارسال رسید</button>');
      if (t.settlement_id) rows.push(`<button type="button" class="btn block ghost" data-action="check-topup" data-id="${Number(t.settlement_id) || 0}">${icon("refresh", 18)}بررسی پرداخت</button>`);
      rows.push('<p class="muted sm">پس از پرداخت، کیف پول خودکار شارژ می‌شود؛ اگر برنگشتید «بررسی پرداخت» را بزنید.</p>');
    }
    if (t.note) rows.push(`<p class="muted sm pre-line">${esc(t.note)}</p>`);
    rows.push(`<p class="muted sm">شمارهٔ پرداخت: ${esc(num(t.payment_id))}</p>`);
    if (t.needs_receipt) rows.push(receiptFormHtml(t.payment_id, t.receipt_mode));
    return rows.join("");
  }

  function recentTopupsHtml(rows, cardMode) {
    if (!rows || !rows.length) return "";
    return `<section class="card list-card" aria-label="شارژهای اخیر"><h2 class="card-title">شارژهای اخیر</h2>
      ${rows.map((r) => `<div class="list-row">
        <span class="list-row-label"><bdi>${esc(money(r.amount))}</bdi><span class="muted sm">، ${esc(core.formatDateTime(r.created_at))}</span></span>
        ${r.waiting_receipt
          ? `<button type="button" class="btn sm" data-action="topup-receipt" data-id="${Number(r.id) || 0}" data-mode="${esc(r.method === "card" ? cardMode || "photo" : "photo")}">${icon("receipt", 18)}ارسال رسید</button>`
          : badge(r.status_fa, TOPUP_STATUS_TONES[r.status] || "warn")}
      </div>`).join("")}
    </section>`;
  }

  const TICKET_TONES = { open: "warn", answered: "ok", closed: "" };

  /** The shop's frequent questions as an accordion; answers are plain text from the server. */
  function faqHtml(items) {
    if (!items || !items.length) return "";
    return `<section class="card list-card" aria-label="سؤال‌های پرتکرار"><h2 class="card-title">سؤال‌های پرتکرار</h2>
      ${items.map((q) => `<details class="faq-item">
        <summary><span class="row-icon tone-sky">${icon("help")}</span><span class="list-row-label">${esc(q.question)}</span>${icon("chevron", 16)}</summary>
        <p class="faq-answer pre-line">${esc(q.answer)}</p>
      </details>`).join("")}
    </section>`;
  }

  function supportHtml(data) {
    const contacts = (data && data.contacts) || [];
    const tickets = (data && data.tickets) || [];
    return `${faqHtml(data && data.faq)}<section class="card list-card" aria-label="وضعیت اتصال">
        <button type="button" class="list-row" data-action="goto" data-view="servers">
          <span class="row-icon tone-green">${icon("chart")}</span><span class="list-row-label">وضعیت سرورها</span>${icon("chevron", 16)}</button>
      </section><section class="card" aria-label="پشتیبانی">
        <p class="pre-line">${esc(data.text || "")}</p>
        ${data.accepts_new === false
          ? '<p class="muted sm">ثبت تیکت تازه فعلاً بسته است؛ از راه‌های ارتباطی زیر استفاده کنید.</p>'
          : '<button type="button" class="btn block" data-action="ticket-new">' + icon("plus", 18) + 'تیکت جدید</button>'}
        ${contacts.length ? `<div class="btn-col">${contacts.map((c, i) => `<button type="button" class="btn ghost block" data-action="open-contact" data-index="${i}">${icon("chat", 18)}گفتگو با ${esc(c.title)}</button>`).join("")}</div>` : ""}
      </section>
      <section class="card list-card" aria-label="تیکت‌های من"><h2 class="card-title">تیکت‌های من</h2>
        ${tickets.length ? tickets.map((t) => `<button type="button" class="list-row" data-action="open-ticket" data-id="${Number(t.id) || 0}">
          <span class="list-row-label"><span>${esc(t.subject)}</span><span class="muted sm">، <bdi>#${esc(num(t.id))}</bdi></span></span>
          ${t.has_new_answer ? badge("پاسخ تازه", "ok") : badge(t.status_fa, TICKET_TONES[t.status] || "")}
        </button>`).join("") : '<p class="muted sm">هنوز تیکتی ندارید.</p>'}
      </section>`;
  }

  /** Today's delivered sales of this desk's shop against yesterday; the line under it says the change. */
  function todayCardHtml(t) {
    if (!t) return "";
    const pct = t.change_pct == null ? null : Number(t.change_pct);
    let change = "";
    if (pct != null && Number.isFinite(pct)) {
      change = pct === 0 ? "برابر با دیروز" : `${num(Math.abs(pct))}٪ ${pct > 0 ? "بیشتر" : "کمتر"} از دیروز`;
    } else if (Number(t.revenue) > 0) {
      change = "دیروز فروشی نبود";
    }
    return `<section class="card" aria-label="امروز"><div class="card-head"><h2 class="card-title">امروز</h2>
        ${change ? badge(change, pct > 0 ? "ok" : pct < 0 ? "warn" : "") : ""}</div>
      ${statsHtml(t, [["revenue", `فروش امروز از ${num(t.orders)} سفارش`, true, "wallet", "green"]])}
    </section>`;
  }

  const DESK_TABS = [["waiting", "منتظر پاسخ"], ["answered", "پاسخ‌داده"]];

  /** The desk's tickets in one tab; the segmented control switches between waiting and answered. */
  function deskListHtml(items, hasMore, tab) {
    const seg = `<div class="seg" role="group" aria-label="فهرست تیکت‌ها">${DESK_TABS.map(([id, label]) =>
      `<button type="button" data-action="desk-tab" data-tab="${id}" aria-pressed="${id === tab}">${label}</button>`).join("")}</div>`;
    if (!items || !items.length) {
      return seg + emptyHtml(tab === "answered" ? "تیکت پاسخ‌داده‌ای باز نیست." : "تیکتی منتظر پاسخ نیست.");
    }
    const rows = items.map((t) => `<button type="button" class="list-row" data-action="open-desk-ticket" data-id="${Number(t.id) || 0}">
        <span class="tx-meta"><strong>${esc(t.subject)}</strong>
          <span class="muted sm"><bdi dir="auto">${esc(t.customer)}</bdi>، <bdi>#${esc(num(t.id))}</bdi>${t.updated_at ? "، " + esc(core.formatRelative(t.updated_at)) : ""}</span></span>
        ${icon("chevron", 16)}</button>`).join("");
    return `${seg}<section class="card list-card" aria-label="تیکت‌ها">${rows}</section>
      ${hasMore ? '<button type="button" class="btn ghost block" data-action="desk-more">' + icon("more", 18) + 'تیکت‌های قدیمی‌تر</button>' : ""}`;
  }

  function deskBubbleHtml(m) {
    const who = m.internal ? "یادداشت داخلی" : m.from_staff ? "پشتیبانی" : "مشتری";
    const cls = m.internal ? " is-staff is-note" : m.from_staff ? " is-staff" : " is-mine";
    return `<li class="bubble${cls}"><span class="bubble-who muted sm">${who}، ${esc(core.formatDateTime(m.created_at))}</span>
      <p class="pre-line">${esc(m.body)}</p>${m.attachment ? '<span class="muted sm">📎 پیوست در ربات یا پنل دیده می‌شود</span>' : ""}</li>`;
  }

  /** A desk ticket: the thread, canned replies that fill the box, one primary «ارسال پاسخ», and closing as a row below. */
  function deskThreadHtml(t) {
    const id = Number(t.id) || 0;
    const canned = (t.canned || []).filter((c) => c && c.title);
    const head = `<header class="view-head">
        <div><span class="muted sm"><bdi dir="auto">${esc(t.customer)}</bdi>، تیکت <bdi>#${esc(num(id))}</bdi></span><h1>${esc(t.subject)}</h1></div>
        <button type="button" class="icon-btn" data-action="desk-refresh" data-id="${id}" aria-label="به‌روزرسانی گفتگو">${icon("refresh")}</button>
      </header>
      <div class="card-head">${badge(t.status_fa, TICKET_TONES[t.status] || "")}</div>
      <ol class="thread" aria-label="پیام‌ها">${(t.messages || []).map(deskBubbleHtml).join("")}</ol>`;
    if (t.is_closed) return head + '<p class="muted sm center">این تیکت بسته شده است.</p>';
    return head + `<form class="ticket-form" data-form="desk-reply" data-id="${id}">
        ${canned.length ? `<div class="canned-list" aria-label="پاسخ‌های آماده">${canned.map((c, i) =>
          `<button type="button" class="btn ghost" data-action="desk-canned" data-index="${i}">${icon("chat", 18)}${esc(c.title)}</button>`).join("")}</div>` : ""}
        <label class="form-field"><span class="visually-hidden">پاسخ</span><textarea name="body" rows="4" maxlength="${limitOf(t.reply_max, 3500)}" placeholder="پاسخ خود را بنویسید" aria-describedby="desk-format-${id}"></textarea></label>
        <p class="muted sm" id="desk-format-${id}"><span dir="ltr">**پررنگ**</span>، <span dir="ltr">__کج__</span> و <span dir="ltr">[متن](https://…)</span> در تلگرام قالب‌بندی می‌شوند.</p>
        <button type="submit" class="btn block">${icon("send", 18)}ارسال پاسخ</button>
      </form>
      <section class="card list-card" aria-label="بستن تیکت">
        ${actionRow("desk-close", id, "close", "بستن تیکت", { danger: true })}
      </section>`;
  }

  /** Positive whole number or ``fallback``: the server's limit, the old default if it sent none. */
  function limitOf(value, fallback) {
    const n = Number(value);
    return Number.isInteger(n) && n > 0 ? n : fallback;
  }

  /**
   * ``limits``: the support payload's ``subject_max``, ``subject_hint``, ``body_max`` and ``categories``.
   * The subject has no ``maxlength``: a longer one is refused with a message on submit, never cut silently.
   */
  function ticketNewFormHtml(limits) {
    const l = limits || {};
    const subjectMax = limitOf(l.subject_max, 30);
    const categories = Array.isArray(l.categories) ? l.categories : [];
    const categoryField = categories.length
      ? `<fieldset class="field-group"><legend>دسته</legend>${pickList("category", "دسته", categories.map((c, i) =>
        ({ value: Number(c.id) || 0, label: c.title, on: i === 0 })))}</fieldset>`
      : "";
    const subjectHint = l.subject_hint || `کوتاه بنویسید، حداکثر ${num(subjectMax)} حرف.`;
    return `<form class="ticket-form" data-form="ticket-new" data-subject-max="${subjectMax}">
      ${categoryField}
      <label class="form-field"><span>موضوع</span><input type="text" name="subject" autocomplete="off"><span class="muted sm">${esc(subjectHint)}</span></label>
      <label class="form-field"><span>متن پیام</span><textarea name="body" rows="5" maxlength="${limitOf(l.body_max, 2000)}"></textarea></label>
      <button type="submit" class="btn block">${icon("check", 18)}ثبت تیکت</button>
    </form>`;
  }

  /** A closed ticket takes a reply only when the desk still reopens it (``can_reply``). */
  function canReplyTicket(t) {
    return t.can_reply === undefined ? !t.is_closed : !!t.can_reply;
  }

  /** The customer's ticket: the thread, one primary «ارسال», and closing as a row below while it is open. */
  function ticketThreadHtml(t) {
    const id = Number(t.id) || 0;
    return `<header class="view-head">
        <div><span class="muted sm">تیکت <bdi>#${esc(num(id))}</bdi></span><h1>${esc(t.subject)}</h1></div>
        <button type="button" class="icon-btn" data-action="refresh-ticket" data-id="${id}" aria-label="به‌روزرسانی گفتگو">${icon("refresh")}</button>
      </header>
      <div class="card-head">${badge(t.status_fa, TICKET_TONES[t.status] || "")}</div>
      <ol class="thread" aria-label="پیام‌ها">${(t.messages || []).map((m) => `<li class="bubble${m.from_staff ? " is-staff" : " is-mine"}">
        <span class="bubble-who muted sm">${m.from_staff ? "پشتیبانی" : "شما"}، ${esc(core.formatDateTime(m.created_at))}</span>
        <p class="pre-line">${esc(m.body)}</p>${m.attachment ? '<span class="muted sm">📎 پیوست در ربات فرستاده شد</span>' : ""}</li>`).join("")}</ol>
      ${!canReplyTicket(t)
        ? '<p class="muted sm center">این تیکت بسته شده است؛ برای ادامه، تیکت تازه بسازید.</p>'
        : `<form class="ticket-form" data-form="ticket-reply" data-id="${id}">
          ${t.is_closed ? '<p class="muted sm">پاسخ شما همین تیکت را دوباره باز می‌کند.</p>' : ""}
          <label class="form-field"><span class="visually-hidden">پاسخ شما</span><textarea name="body" rows="3" maxlength="${limitOf(t.body_max, 2000)}" placeholder="پاسخ خود را بنویسید"></textarea></label>
          <button type="submit" class="btn block">${icon("send", 18)}ارسال</button>
        </form>`}
      ${t.is_closed ? "" : `<section class="card list-card" aria-label="بستن تیکت">
        ${actionRow("ticket-close", id, "close", "بستن تیکت", { danger: true })}
      </section>`}`;
  }

  /** ``keys``: [key, label, isMoney, icon, tone] per tile; money tiles span the row. */
  function statsHtml(stats, keys, { columns } = {}) {
    const s = stats || {};
    return `<div class="tile-grid${columns === 2 ? " cols-2" : ""}">${keys.map(([key, label, isMoney, iconName, tone]) =>
      `<div class="tile stat-tile${isMoney ? " is-wide" : ""}">
        ${iconName ? `<span class="row-icon tone-${TONES.has(tone) ? tone : "brand"}">${icon(iconName, 18)}</span>` : ""}
        <span class="stat-text"><strong>${esc(isMoney ? money(s[key]) : num(s[key]))}</strong><span>${esc(label)}</span></span>
      </div>`
    ).join("")}</div>`;
  }

  /**
   * Counts that need someone to act: an in-app screen when allowed, else the panel page when one exists.
   * ``items``: [statKey, label, panelLinkId, inAppView, icon, tone].
   */
  function attentionListHtml(stats, links, items, inAppViews) {
    const byId = new Map((links || []).map((l) => [l.id, l]));
    const inApp = inAppViews || new Set();
    const rows = items
      .filter(([key]) => Number((stats || {})[key]) > 0)
      .map(([key, label, linkId, view, iconName, tone]) => {
        const link = byId.get(linkId);
        const body = `<span class="row-icon tone-${TONES.has(tone) ? tone : "amber"}">${icon(iconName || "clock")}</span>
          <span class="list-row-label">${esc(label)}</span><span class="count">${esc(num(stats[key]))}</span>`;
        if (view && inApp.has(view)) {
          return `<button type="button" class="list-row" data-action="goto" data-view="${esc(view)}">${body}</button>`;
        }
        return link
          ? `<button type="button" class="list-row" data-action="open-panel" data-path="${esc(link.path)}">${body}</button>`
          : `<div class="list-row">${body}</div>`;
      });
    if (!rows.length) return `<p class="all-clear">${icon("auto", 18)}<span>کار معوقی نیست.</span></p>`;
    return rows.join("");
  }

  // Icon and colour of each web-panel shortcut the server lists (by link id).
  const PANEL_LINK_LOOKS = {
    dashboard: ["chart", "sky"], home: ["chart", "sky"], finance: ["wallet", "green"],
    users: ["users", "blue"], resellers: ["store", "purple"], tickets: ["headset", "pink"], shop: ["ops", "teal"],
  };

  /** In-app shortcuts (``leading``) first, then one tile per web-panel link from the server. */
  /** ``badges`` maps a panel link id to a count shown on its tile (open tickets, for one). */
  function panelShortcutsHtml(links, { title, leading, badges } = {}) {
    const counts = badges || {};
    const panel = (links || []).map((l) => {
      const [iconName, tone] = PANEL_LINK_LOOKS[l.id] || ["external", "brand"];
      return { action: "open-panel", attrs: { path: l.path }, icon: iconName, tone, label: l.label, badge: counts[l.id] };
    });
    const items = (leading || []).concat(panel);
    const missing = panel.length ? "" : `<section class="card"><p class="muted sm">آدرس پنل وب در دسترس نیست.</p></section>`;
    return shortcutsHtml(items, title || "میانبرها") + missing;
  }

  /** ``previous`` is the tab just left; it settles back down while the new one rises. */
  function navHtml(nav, active, previous) {
    return (nav || []).map((item) => {
      const current = item.id === active;
      const leaving = !current && previous && item.id === previous;
      const cls = `nav-btn${current ? " is-active" : ""}${leaving ? " is-leaving" : ""}`;
      return `<button type="button" class="${cls}" data-action="goto" data-view="${esc(item.id)}"${current ? ' aria-current="page"' : ""}><span class="nav-icon">${icon(item.icon, 22)}</span><span>${esc(item.label)}</span></button>`;
    }).join("");
  }

  /** Visible way back for screens below a tab (Telegram's own Back button is easy to miss). */
  function backBarHtml(label) {
    return `<button type="button" class="back-link" data-action="back">${icon("back", 18)}<span>بازگشت به ${esc(label)}</span></button>`;
  }

  function guideListHtml(guides, serviceId) {
    if (!guides || !guides.length) return emptyHtml("هنوز آموزشی تعریف نشده است.");
    const sid = Number(serviceId) || 0;
    return `<p class="muted sm">برنامهٔ دستگاه خود را انتخاب کنید.</p>
      <div class="plan-list">${guides.map((g) => `<button type="button" class="plan-option" data-action="open-guide" data-guide="${esc(g.id)}" data-id="${sid}">
        <span class="plan-meta"><strong>${esc(g.title)}</strong>${g.media_count ? `<span class="muted sm">${esc(num(g.media_count))} عکس یا ویدیو</span>` : ""}</span>${icon("chevron", 16)}
      </button>`).join("")}</div>`;
  }

  function guideHtml(guide, serviceId, canOpenSubscription) {
    const sid = Number(serviceId) || 0;
    return `<p class="pre-line">${esc(guide.body)}</p>
      <div class="btn-col">
        ${guide.opens_subscription && canOpenSubscription ? `<button type="button" class="btn block" data-action="open-link" data-id="${sid}">${icon("link", 18)}افزودن اشتراک به برنامه</button>` : ""}
        ${(guide.links || []).map((link, i) => `<button type="button" class="btn ghost block" data-action="open-guide-link" data-guide="${esc(guide.id)}" data-index="${i}">${icon("external", 18)}${esc(link.label)}</button>`).join("")}
        ${guide.media_count ? `<button type="button" class="btn ghost block" data-action="send-guide" data-guide="${esc(guide.id)}">${icon("send", 18)}ارسال آموزش کامل با عکس و ویدیو در ربات</button>` : ""}
        <button type="button" class="btn ghost block" data-action="guides" data-id="${sid}">${icon("back", 16)} همهٔ آموزش‌ها</button>
      </div>`;
  }

  /* ---------- club: points, invites, rewards ---------- */

  function pointsText(value) {
    return `${num(value)} امتیاز`;
  }

  function rewardValueText(r) {
    const value = Number(r.value) || 0;
    if (r.type === "traffic_gb") return `${num(value)} گیگ ترافیک`;
    if (r.type === "time_days") return `${num(value)} روز اعتبار`;
    if (r.type === "wallet_credit") return `${money(value)} اعتبار کیف پول`;
    if (r.type === "discount_percent") return `${num(value)}٪ تخفیف`;
    if (r.type === "service_plan") return r.plan_name ? `سرویس ${r.plan_name}` : (r.type_label || "");
    return r.type_label || "";
  }

  /** The reward's amount alone («۵ گیگ», «۵۰,۰۰۰ تومان»): its name already says what it is. */
  function rewardAmountText(r) {
    const value = Number(r.value) || 0;
    if (r.type === "traffic_gb") return `${num(value)} گیگ`;
    if (r.type === "time_days") return `${num(value)} روز`;
    if (r.type === "wallet_credit") return money(value);
    if (r.type === "discount_percent") return `${num(value)}٪`;
    if (r.type === "service_plan") return r.plan_name || r.type_label || "";
    return r.type_label || "";
  }

  function clubPointsHtml(club) {
    const tier = club.tier || {};
    const next = tier.points_to_next == null ? "" : `<p class="hero-sub">${esc(pointsText(tier.points_to_next))} تا سطح بعد</p>`;
    return heroHtml({
      label: "امتیاز شما",
      chip: tier.name || "",
      value: num(club.points),
      footer: `${next}<p class="hero-sub">امتیاز این ماه: <bdi>${esc(num(club.month_points))}</bdi></p>`,
    });
  }

  function clubReferralHtml(ref) {
    const r = ref || {};
    const link = core.safeUrl(r.link);
    return `<section class="card" aria-label="دعوت دوستان"><h2 class="card-title">دعوت دوستان</h2>
      <p class="muted sm">با لینک یا کد خودتان دوستانتان را دعوت کنید و امتیاز بگیرید.</p>
      ${link ? copyRow("لینک دعوت", link) : ""}
      ${r.code ? copyRow("کد دعوت", r.code) : ""}
      <div class="tile-grid cols-2">
        <div class="tile"><span>دعوت‌های موفق</span><strong>${esc(num(r.invited))}</strong></div>
        <div class="tile"><span>امتیاز از دعوت</span><strong>${esc(num(r.earned_points))}</strong></div>
      </div>
      ${link ? '<button type="button" class="btn block" data-action="share-invite">' + icon("share", 18) + 'ارسال لینک برای دوستان</button>' : ""}
    </section>`;
  }

  function clubRewardsHtml(rewards) {
    const rows = rewards || [];
    return `<section class="card list-card" aria-label="جوایز"><h2 class="card-title">جوایز</h2>
      ${rows.length ? rows.map((r) => `<div class="list-row">
        <span class="list-row-label"><span>${esc(r.name)}</span>
          <span class="muted sm reward-desc"><bdi>${esc(rewardAmountText(r))}</bdi>، ${esc(pointsText(r.cost))}</span>
          ${r.description ? `<span class="muted sm pre-line reward-desc">${esc(r.description)}</span>` : ""}</span>
        <button type="button" class="btn sm${r.affordable ? "" : " ghost"}" data-action="redeem-reward" data-id="${Number(r.id) || 0}"${r.affordable ? "" : ' disabled aria-disabled="true"'}>${icon("gift", 18)}${r.affordable ? "دریافت" : "امتیاز کافی نیست"}</button>
      </div>`).join("") : '<p class="muted sm">هنوز جایزه‌ای تعریف نشده است.</p>'}
    </section>`;
  }

  function discountLimitText(d) {
    const parts = [`${num(d.percent)}٪ تخفیف`];
    if (Number(d.min_purchase) > 0) parts.push(`خرید از ${money(d.min_purchase)}`);
    if (d.max_discount != null) parts.push(`حداکثر ${money(d.max_discount)}`);
    if (d.expires_at) parts.push(`تا ${core.formatDateTime(d.expires_at)}`);
    return parts.join("، ");
  }

  function clubDiscountsHtml(discounts) {
    const rows = discounts || [];
    if (!rows.length) return "";
    return `<section class="card" aria-label="کدهای تخفیف من"><h2 class="card-title">کدهای تخفیف من</h2>
      ${rows.map((d) => copyRow(discountLimitText(d), d.code)).join("")}
      <p class="muted sm">هنگام خرید سرویس، کد را در بخش «کد تخفیف» وارد کنید.</p>
    </section>`;
  }

  function pointsHistoryRowsHtml(items) {
    return (items || []).map((t) => {
      const amount = Number(t.amount) || 0;
      return `<div class="tx-row">
        <span class="tx-meta"><span>${esc(t.label || "—")}</span><span class="muted sm">${esc(core.formatDateTime(t.created_at))}</span></span>
        <span class="tx-amt${amount >= 0 ? " is-plus" : " is-minus"}"><span class="visually-hidden">${amount < 0 ? "مصرف" : "دریافت"}</span><span aria-hidden="true">${amount > 0 ? "+" : amount < 0 ? "−" : ""}</span><bdi>${esc(num(Math.abs(amount)))}</bdi></span>
      </div>`;
    }).join("");
  }

  function clubHistoryHtml(items, hasMore) {
    return `<section class="card" aria-label="تاریخچهٔ امتیاز"><h2 class="card-title">تاریخچهٔ امتیاز</h2>
      ${items && items.length ? pointsHistoryRowsHtml(items) : '<p class="muted sm">هنوز امتیازی نگرفته‌اید.</p>'}
      ${hasMore ? '<button type="button" class="btn ghost block" data-action="club-history-more">' + icon("more", 18) + 'موارد بیشتر</button>' : ""}
    </section>`;
  }

  /** What a spin costs now and how far today's allowance went, as short facts under the wheel. */
  function wheelFacts(w) {
    const facts = [];
    if (Number(w.free_spins_left) > 0) facts.push(`${num(w.free_spins_left)} چرخش رایگان دارید`);
    else if (Number(w.spin_cost) > 0) facts.push(`هر چرخش ${num(w.spin_cost)} امتیاز · امتیاز شما ${num(w.points)}`);
    else facts.push("چرخش رایگان است");
    if (Number(w.daily_limit) > 0) facts.push(`امروز ${num(w.spins_today)} از ${num(w.daily_limit)} چرخش`);
    if (Number(w.min_wallet) > 0) facts.push(`حداقل موجودی ${money(w.min_wallet)} · موجودی شما ${money(w.wallet)}`);
    return facts;
  }

  // Neutral slices alternate with the panel's soft brand tint; an odd count ends on the grey third tone.
  const WHEEL_TONES = ["a", "b"];
  const WHEEL_LABEL_MAX = 14;
  const WHEEL_R = 84;

  function wheelLabel(text) {
    const chars = Array.from(String(text || ""));
    return chars.length > WHEEL_LABEL_MAX ? chars.slice(0, WHEEL_LABEL_MAX - 1).join("") + "…" : chars.join("");
  }

  /** Point on a circle of radius ``r`` at ``deg`` clockwise from the top. */
  function wheelPoint(deg, r) {
    const rad = (deg - 90) * Math.PI / 180;
    return `${(r * Math.cos(rad)).toFixed(2)} ${(r * Math.sin(rad)).toFixed(2)}`;
  }

  /** Tones round the wheel with no two neighbours alike, the last next to the first included. */
  function wheelTones(count) {
    const tones = Array.from({ length: count }, (_, i) => WHEEL_TONES[i % 2]);
    if (count > 1 && count % 2) tones[count - 1] = "c";
    return tones;
  }

  function wheelWedge(i, step, count) {
    if (count === 1) return `M0 ${-WHEEL_R} A${WHEEL_R} ${WHEEL_R} 0 1 1 0 ${WHEEL_R} A${WHEEL_R} ${WHEEL_R} 0 1 1 0 ${-WHEEL_R} Z`;
    const start = i * step;
    return `M0 0 L${wheelPoint(start, WHEEL_R)} A${WHEEL_R} ${WHEEL_R} 0 ${step > 180 ? 1 : 0} 1 ${wheelPoint(start + step, WHEEL_R)} Z`;
  }

  // Labels sit between the hub and the rim; a long one gets smaller type instead of running under the hub.
  const WHEEL_LABEL_FROM = 30;
  const WHEEL_LABEL_TO = WHEEL_R - 5;
  const WHEEL_LABEL_SIZE = 9;
  const WHEEL_LABEL_MIN = 6;
  // One type size for the whole wheel reads calmer; only a label that cannot fit at it gets smaller.
  const WHEEL_LABEL_SHARED_MIN = 7;

  /** Type size (disc units) that fits ``label`` along the radius and inside a slice of ``step`` degrees. */
  function wheelLabelSize(label, step) {
    const length = WHEEL_LABEL_TO - WHEEL_LABEL_FROM;
    const byLength = length / (Math.max(1, Array.from(label).length) * 0.56);
    const byWidth = 2 * WHEEL_LABEL_FROM * Math.tan(Math.min(step, 90) * Math.PI / 360) * 1.1;
    return Math.max(WHEEL_LABEL_MIN, Math.min(WHEEL_LABEL_SIZE, byLength, byWidth));
  }

  function wheelLabelSvg(seg, mid, step, shared) {
    const label = wheelLabel(seg.label);
    const size = Math.min(shared, wheelLabelSize(label, step));
    // Along the radius; on the left half turned half a turn so no label is upside down.
    const flipped = mid > 180;
    const turn = (flipped ? mid + 90 : mid - 90).toFixed(2);
    const shift = ((flipped ? -1 : 1) * (WHEEL_LABEL_FROM + WHEEL_LABEL_TO) / 2).toFixed(2);
    return `<text class="wheel-label${seg.empty ? " is-empty" : ""}" transform="rotate(${turn}) translate(${shift} 0)"
      text-anchor="middle" dominant-baseline="central" font-size="${size.toFixed(1)}">${esc(label)}</text>`;
  }

  /** The turning part: the slices clockwise from the pointer at the top, in the server's prize order. */
  function wheelDiscSvg(segments, winId) {
    const step = 360 / segments.length;
    const tones = wheelTones(segments.length);
    const fitted = segments.map((seg) => wheelLabelSize(wheelLabel(seg.label), step));
    const shared = Math.max(WHEEL_LABEL_SHARED_MIN, Math.min(...fitted));
    const slices = segments.map((seg, i) => {
      const d = wheelWedge(i, step, segments.length);
      const win = winId != null && Number(seg.id) === Number(winId) ? `<path class="wheel-win" d="${d}"/>` : "";
      return `<g><path class="wheel-seg tone-${tones[i]}" d="${d}"/>${win}${wheelLabelSvg(seg, i * step + step / 2, step, shared)}</g>`;
    }).join("");
    return `<svg class="wheel-disc" data-wheel-disc viewBox="-100 -100 200 200" role="img" aria-label="گردونهٔ جایزه‌ها">
        <circle r="${WHEEL_R}" class="wheel-face"/>${slices}
      </svg>`;
  }

  /** What stays still around the turning disc: the shadow and bezel under it, and the light over it. */
  function wheelBaseSvg() {
    return `<svg class="wheel-base" viewBox="-100 -100 200 200" aria-hidden="true">
        <defs>
          <linearGradient id="wheel-bezel" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" class="wheel-bezel-top"/><stop offset="1" class="wheel-bezel-bottom"/></linearGradient>
          <filter id="wheel-blur" x="-20%" y="-20%" width="140%" height="140%"><feGaussianBlur stdDeviation="4"/></filter>
        </defs>
        <ellipse class="wheel-shadow" cx="0" cy="12" rx="88" ry="84" filter="url(#wheel-blur)"/>
        <circle r="96" class="wheel-bezel" fill="url(#wheel-bezel)"/>
        <circle r="${WHEEL_R + 2}" class="wheel-groove"/>
      </svg>`;
  }

  function wheelLightSvg() {
    return `<svg class="wheel-light" viewBox="-100 -100 200 200" aria-hidden="true">
        <defs>
          <radialGradient id="wheel-dome" cx="50%" cy="22%" r="78%">
            <stop offset="0" class="wheel-dome-in"/><stop offset="0.55" class="wheel-dome-mid"/><stop offset="1" class="wheel-dome-out"/></radialGradient>
        </defs>
        <circle r="${WHEEL_R}" fill="url(#wheel-dome)"/>
        <circle r="95.5" class="wheel-rim-light"/>
      </svg>`;
  }

  /** The centre of the wheel is its spin button: a circle, and the only control of the card. */
  function wheelHubHtml(canSpin) {
    return canSpin
      ? `<button type="button" class="wheel-hub is-ready" data-action="wheel-spin" aria-label="چرخاندن گردونه">${icon("gift", 20)}<span>بچرخان</span></button>`
      : `<button type="button" class="wheel-hub" disabled aria-label="چرخش الان ممکن نیست">${icon("clock", 20)}</button>`;
  }

  function wheelStageHtml(segments, w, winId) {
    return `<div class="wheel-stage${w.can_spin ? " can-spin" : ""}">
      ${wheelBaseSvg()}${wheelDiscSvg(segments, winId)}${wheelLightSvg()}
      <svg class="wheel-pointer" viewBox="0 0 24 22" aria-hidden="true"><path d="M12 21 L3 5 Q2 2 5 2 H19 Q22 2 21 5 Z"/></svg>
      ${wheelHubHtml(w.can_spin)}
    </div>`;
  }

  /** The wheel in the club: the drawn wheel (or the prize list when it is too big to draw), its facts, and why it cannot spin. */
  /** ``opts.titled: false`` drops the card title where the screen already shows it (the wheel screen). */
  function wheelCardHtml(data, opts) {
    const titled = !opts || opts.titled !== false;
    const w = data && data.wheel;
    if (!w || !w.enabled) return "";
    const segments = ((data && data.segments) || []).filter((seg) => seg && seg.id != null);
    const prizes = ((data && data.prizes) || []).filter(Boolean);
    const free = Number(w.free_spins_left) > 0 ? badge(`${num(w.free_spins_left)} چرخش رایگان`, "ok") : "";
    const drawn = segments.length > 0;
    const prizeList = prizes.length ? `<div class="prize-list" aria-label="جایزه‌ها">${prizes.map((p) => badge(p, "")).join("")}</div>` : "";
    const spinButton = !drawn && w.can_spin ? '<button type="button" class="btn ghost block" data-action="wheel-spin">' + icon("wheel", 18) + 'بچرخان</button>' : "";
    const blocked = w.can_spin ? "" : `<div class="notice is-warn" role="status"><span class="notice-icon">${icon("clock", 20)}</span>
        <div class="notice-body"><strong>${esc(w.block_reason || "الان امکان چرخش نیست.")}</strong></div></div>`;
    return `<section class="card wheel-card" aria-label="چرخ شانس">
      ${titled || free ? `<div class="wheel-head">${titled ? '<h2 class="card-title">چرخ شانس</h2>' : ""}${free}</div>` : ""}
      ${drawn ? wheelStageHtml(segments, w, data.last_prize_id) : prizeList}
      <div class="wheel-facts">${wheelFacts(w).map((fact) => badge(fact, "")).join("")}</div>
      ${blocked}${spinButton}
    </section>`;
  }

  /** The turn (degrees) that brings segment ``index`` of ``count`` under the pointer, after whole turns past ``current``. */
  function wheelTurnFor(index, count, current, offset) {
    const step = 360 / count;
    const centre = index * step + step / 2 + (Number(offset) || 0) * step * 0.35;
    const target = ((360 - centre) % 360 + 360) % 360;
    const base = Math.ceil((Number(current) || 0) / 360) * 360;
    return base + 5 * 360 + target;
  }

  // Sparks thrown out of a won prize's mark; miniapp.css gives each its own angle.
  const RESULT_SPARKS = 8;

  function resultMarkHtml(won) {
    const sparks = won
      ? '<span class="result-spark"></span>'.repeat(RESULT_SPARKS)
      : "";
    return `<span class="result-mark" aria-hidden="true"><span class="result-ring"></span><span class="result-ring is-late"></span>${sparks}
      <span class="result-icon">${icon(won ? "gift" : "close", 30)}</span></span>`;
  }

  /** The cost line of a spin result. */
  function spinCostText(res) {
    return res.used_free_spin ? "چرخش رایگان" : Number(res.cost_points) > 0 ? `${num(res.cost_points)} امتیاز` : "رایگان";
  }

  /**
   * The result popup's body: a green mark for a prize, red for none, the prize and its cost, and the
   * one next step that fits (copy the code, find the gift, spin the won spin). ``wheel`` is the wheel
   * the server returned with the result; «دوباره بچرخان» shows only while it can spin.
   */
  // A gift settled from the popup reports in its tone; ``unknown`` means the answer was lost on the way.
  const WHEEL_GIFT_DONE = { applied: "is-ok", review: "is-warn", unknown: "is-warn" };
  const WHEEL_GIFT_KEPT = "هدیه در «هدیه‌های من» در صفحهٔ باشگاه می‌ماند.";

  function isServicePrize(r) {
    return !!r && r.prize_type === "service_plan";
  }

  /** True while the popup itself still offers a step for the won gift: claiming it, or putting it on a service. */
  function wheelGiftPending(r, g) {
    if (!r || !r.gift_id || !g || WHEEL_GIFT_DONE[g.status]) return false;
    return isServicePrize(r) || (g.status === "ready" && !!(g.services && g.services.length));
  }

  function wheelGiftNoticeHtml(tone, text) {
    return `<p class="notice ${tone} result-gift-note" role="status">${esc(faDigits(text))}</p>`;
  }

  function wheelGiftPickerHtml(g) {
    const picked = Number(g.picked) || 0;
    const options = g.services.map((s) => {
      const id = Number(s.id) || 0;
      const on = id === picked;
      return `<button type="button" class="plan-option${on ? " is-selected" : ""}" role="radio" aria-checked="${on}" data-action="wheel-gift-pick" data-service="${id}">
        <span class="plan-meta"><strong dir="ltr">${esc(s.name)}</strong></span></button>`;
    }).join("");
    return `<p class="muted sm">به کدام سرویس اضافه شود؟ بعد از اعمال، هدیه جابه‌جا نمی‌شود.</p>
      ${g.error ? wheelGiftNoticeHtml("is-danger", g.error) : ""}
      <div class="plan-list result-gift-list" role="radiogroup" aria-label="سرویس‌ها">${options}</div>
      <button type="button" class="btn block" data-action="wheel-gift-apply"${picked ? "" : " disabled"}>${icon("check", 18)}اعمال روی سرویس</button>`;
  }

  /** The won gift's own step inside the popup: a service picker for volume and days, a claim for a plan. */
  function wheelGiftHtml(r, g) {
    if (!r || !r.gift) return "";
    if (!r.gift_id || !g || g.status === "error") return `<p class="muted sm">${WHEEL_GIFT_KEPT}</p>`;
    if (WHEEL_GIFT_DONE[g.status]) return wheelGiftNoticeHtml(WHEEL_GIFT_DONE[g.status], g.message);
    if (isServicePrize(r)) {
      return `${g.error ? wheelGiftNoticeHtml("is-danger", g.error) : ""}
        <p class="muted sm">یک سرویس تازه از این پلن برایتان ساخته می‌شود.</p>
        <button type="button" class="btn block" data-action="wheel-gift-claim">${icon("gift", 18)}دریافت سرویس</button>`;
    }
    if (g.status === "loading") return loadingHtml(1);
    if (!g.services || !g.services.length) {
      return `<p class="muted sm">سرویسی ندارید که این هدیه را بپذیرد (سرویس فعال با حجم و زمان محدود). ${WHEEL_GIFT_KEPT}</p>`;
    }
    return wheelGiftPickerHtml(g);
  }

  /** ``gift`` is the popup's own state of a won volume, days or plan gift; leave it out for any other prize. */
  function wheelResultHtml(r, wheel, gift) {
    const res = r || {};
    const won = !!res.won;
    const eyebrow = won ? "تبریک، برنده شدید" : "بدون جایزه";
    const title = won ? (res.prize_label || "جایزه") : "این بار جایزه‌ای نبود";
    const chips = (won && res.type_label ? badge(res.type_label) : "") + badge("هزینه: " + spinCostText(res));
    const pending = wheelGiftPending(res, gift);
    const again = !pending && res.prize_type === "free_spin" && wheel && wheel.can_spin
      ? '<button type="button" class="btn block" data-action="wheel-spin-again">' + icon("refresh", 18) + 'دوباره بچرخان</button>' : "";
    const label = pending ? "بعداً" : (won ? "عالی" : "باشه");
    const close = `<button type="button" class="btn ${again || pending || !won ? "ghost " : ""}block" data-action="close-sheet">${icon("check", 18)}${label}</button>`;
    return `<div class="result-pop" role="status">${resultMarkHtml(won)}
        <span class="result-eyebrow">${eyebrow}</span>
        <strong class="result-title">${esc(faDigits(title))}</strong>
        <span class="result-chips">${chips}</span></div>
      ${res.discount_code ? rewardCodeHtml(res.discount_code) : ""}
      ${wheelGiftHtml(res, gift)}
      ${again}${close}`;
  }

  function cashbackOfferText(o) {
    const events = o.events && o.events.length ? " برای " + o.events.join(" و ") : "";
    const value = o.percent != null ? `${num(Number(o.percent).toFixed(2).replace(/\.?0+$/, ""))}٪` : money(o.fixed_amount);
    const parts = [o.gift ? `${faDigits(o.gift)} هدیه${events}` : `${value} کش‌بک${events}`];
    if (o.max_per_order != null) parts.push(`تا سقف ${money(o.max_per_order)}`);
    if (Number(o.min_order_amount) > 0) parts.push(`از خرید ${money(o.min_order_amount)} به بالا`);
    if (o.first_purchase_only) parts.push("فقط اولین خرید");
    const until = core.formatDate(o.ends_at);
    if (until) parts.push(`تا ${until}`);
    return parts.join("، ");
  }

  /** Cashback offers running now and the customer's cashback still on its way; nothing when both are empty. */
  function cashbackCardHtml(c) {
    if (!c || !c.enabled) return "";
    const offers = c.offers || [];
    const pending = c.pending || [];
    if (!offers.length && !pending.length) return "";
    return `<section class="card list-card" aria-label="کش‌بک"><h2 class="card-title">کش‌بک</h2>
      ${offers.map((o) => `<div class="order-row"><span class="tx-meta"><strong>${esc(o.name)}</strong>
        <span class="muted sm">${esc(cashbackOfferText(o))}</span></span></div>`).join("")}
      ${pending.length ? `<div class="order-row"><span class="tx-meta"><strong>در راه کیف پول شما</strong>
        <span class="muted sm">بعد از پایان مهلت بررسی به موجودی اضافه می‌شود.</span></span>
        <span class="order-side"><bdi class="order-amt">${esc(money(c.pending_total))}</bdi></span></div>
      ${pending.map((p) => `<div class="order-row"><span class="tx-meta"><span>${esc(faDigits(p.label))}</span>
        <span class="muted sm">از ${esc(core.formatDate(p.available_at) || "—")}</span></span>
        <span class="order-side"><bdi class="order-amt">${esc(money(p.amount))}</bdi></span></div>`).join("")}` : ""}
    </section>`;
  }

  const GIFT_TONES = { available: "ok", pending: "", applying: "warn", review: "warn" };

  function giftDetailText(g) {
    if (g.status === "available") return `مهلت استفاده تا ${core.formatDate(g.expires_at) || "—"}`;
    if (g.status === "pending") return `قابل استفاده از ${core.formatDate(g.available_at) || "—"}`;
    if (g.status === "applying") return "در حال اعمال روی سرویس";
    return "در حال بررسی پشتیبانی";
  }

  /** The customer's invite gifts of volume or days; nothing while there are none. */
  /** A service gift is received as a new service; a volume or days gift goes on a chosen service. */
  function giftActionHtml(g) {
    const id = Number(g.id) || 0;
    return g.is_service
      ? `<button type="button" class="btn sm" data-action="claim-gift" data-id="${id}">${icon("gift", 18)}دریافت</button>`
      : `<button type="button" class="btn sm" data-action="use-gift" data-id="${id}">${icon("gift", 18)}استفاده</button>`;
  }

  function giftsCardHtml(data) {
    const gifts = (data && data.gifts) || [];
    if (!gifts.length) return "";
    return `<section class="card list-card" aria-label="هدیه‌های من"><h2 class="card-title">هدیه‌های من</h2>
      ${gifts.map((g) => `<div class="list-row">
        <span class="list-row-label"><span><bdi>${esc(faDigits(g.label))}</bdi></span>
          <span class="muted sm reward-desc">${esc(g.source)}، ${esc(giftDetailText(g))}</span></span>
        ${g.status === "available" ? giftActionHtml(g) : badge(g.status_label || "", GIFT_TONES[g.status] || "")}
      </div>`).join("")}
    </section>`;
  }

  /** Which service the gift goes on; a confirmation follows the tap. */
  function giftServicePickerHtml(gift, services) {
    if (!services || !services.length) {
      return emptyHtml(`سرویسی ندارید که این هدیه را بپذیرد (سرویس فعال با حجم و زمان محدود). تا ${core.formatDate(gift.expires_at) || "—"} فرصت دارید.`);
    }
    return `<p class="muted sm"><bdi>${esc(faDigits(gift.label))}</bdi> به کدام سرویس اضافه شود؟ بعد از اعمال، هدیه جابه‌جا نمی‌شود.</p>
      <div class="plan-list">${services.map((s) => `<button type="button" class="plan-option" data-action="apply-gift" data-id="${Number(gift.id) || 0}" data-service="${Number(s.id) || 0}">
        <span class="plan-meta"><strong dir="ltr">${esc(s.name)}</strong></span>${icon("chevron", 16)}
      </button>`).join("")}</div>`;
  }

  const SERVER_TONES = { healthy: "ok", degraded: "warn", down: "danger" };

  /** Published server checks, as the shop's staff chose to show them; never a probe started from here. */
  function serversHtml(items, hasMore) {
    if (!items || !items.length) return emptyHtml("وضعیت سرورها هنوز منتشر نشده است.");
    const rows = items.map((s) => `<div class="order-row">
        <span class="tx-meta"><strong dir="auto">${esc(s.name)}</strong>
          <span class="muted sm">${s.checked_at ? "آخرین بررسی " + esc(core.formatDateTime(s.checked_at)) : "هنوز بررسی نشده"}${s.stale ? "، ممکن است قدیمی باشد" : ""}</span></span>
        <span class="order-side">${badge(s.label || "نامشخص", SERVER_TONES[s.status] || "")}</span>
      </div>`).join("");
    return `<section class="card list-card" aria-label="وضعیت سرورها">${rows}</section>
      ${hasMore ? '<button type="button" class="btn ghost block" data-action="servers-more">' + icon("more", 18) + 'سرورهای بیشتر</button>' : ""}`;
  }

  /** ``wheelHtml`` and ``giftsHtml`` are cards the caller draws from their own requests. */
  function clubHtml(club, history, wheelHtml, giftsHtml) {
    if (!club.enabled) {
      return clubReferralHtml(club.referral) + (giftsHtml || "") + '<section class="card"><p class="muted">امتیاز و جوایز فعلاً غیرفعال است.</p></section>';
    }
    return clubPointsHtml(club) + (wheelHtml || "") + clubReferralHtml(club.referral) + (giftsHtml || "") + clubRewardsHtml(club.rewards)
      + clubDiscountsHtml(club.discounts) + clubHistoryHtml(history.items, history.hasMore);
  }

  function rewardCodeHtml(code) {
    return `${copyRow("کد تخفیف", code)}<p class="muted sm">هنگام خرید سرویس، کد را در بخش «کد تخفیف» وارد کنید.</p>`;
  }

  function rewardServicePickerHtml(reward, services) {
    if (!services || !services.length) return emptyHtml("برای این جایزه سرویس فعالی ندارید.");
    return `<p class="muted sm">${esc(rewardValueText(reward))} به کدام سرویس اضافه شود؟ هزینه: ${esc(pointsText(reward.cost))}</p>
      <div class="plan-list">${services.map((s) => `<button type="button" class="plan-option" data-action="redeem-reward-service" data-id="${Number(reward.id) || 0}" data-service="${Number(s.id) || 0}">
        <span class="plan-meta"><strong dir="ltr">${esc(s.name)}</strong></span>${icon("chevron", 16)}
      </button>`).join("")}</div>`;
  }

  /* ---------- receipt review ---------- */

  function reviewKindText(item) {
    if (item.kind === "topup") return "شارژ کیف پول";
    return item.plan_name ? `خرید «${item.plan_name}»` : "خرید سرویس";
  }

  function reviewQueueHtml(data) {
    const items = (data && data.items) || [];
    if (!items.length) return emptyHtml("رسیدی در انتظار بررسی نیست.");
    const total = Number(data.total) || items.length;
    return `<section class="card list-card" aria-label="رسیدهای در انتظار">
      ${total > items.length ? `<p class="muted sm">${esc(num(items.length))} رسید قدیمی‌تر از ${esc(num(total))} رسید نمایش داده شده است.</p>` : ""}
      ${items.map((r) => `<button type="button" class="list-row" data-action="open-review" data-id="${Number(r.id) || 0}">
        <span class="list-row-label"><span>${esc(money(r.amount))}</span>
          <span class="muted sm">، ${esc(reviewKindText(r))}</span>
          <span class="muted sm reward-desc"><bdi>${esc(r.payer || "—")}</bdi>، ${esc(core.formatDateTime(r.created_at))}</span></span>
        ${icon("chevron", 16)}
      </button>`).join("")}
    </section>`;
  }

  /** Sheet body for one receipt; ``imageUrl`` is a blob: URL made by the app, or "" while loading. */
  function reviewSheetHtml(item, imageUrl, imageError) {
    const id = Number(item.id) || 0;
    const photo = imageUrl && /^blob:/.test(imageUrl)
      ? `<img class="receipt-photo" src="${esc(imageUrl)}" alt="تصویر رسید پرداخت #${esc(num(id))}">`
      : imageError ? `<p class="muted sm">${esc(imageError)}</p>` : loadingHtml(1);
    const texts = (item.texts || []).map((text) => `<p class="receipt-text pre-line" dir="auto">${esc(text)}</p>`).join("");
    return `${item.has_photo === false ? '<p class="muted sm">این رسید عکس ندارد؛ واریز را در حساب بانک ببینید.</p>' : photo}${texts}
      <div class="kv-list">
        <p><span class="muted">مبلغ</span> <strong>${esc(money(item.amount))}</strong></p>
        <p><span class="muted">نوع</span> ${esc(reviewKindText(item))}</p>
        <p><span class="muted">پرداخت‌کننده</span> <bdi>${esc(item.payer || "—")}</bdi></p>
        <p><span class="muted">زمان</span> ${esc(core.formatDateTime(item.created_at))}</p>
        ${item.trust ? `<p><span class="muted">اعتماد مشتری</span> ${esc(num(item.trust.score))} از ${esc(num(100))}، ${esc(item.trust.label)}</p>` : ""}
      </div>
      <div class="btn-row">
        <button type="button" class="btn" data-action="review-approve" data-id="${id}">${icon("check", 18)}تأیید پرداخت</button>
        <button type="button" class="btn is-danger" data-action="review-reject" data-id="${id}">${icon("close", 18)}رد پرداخت</button>
      </div>`;
  }

  /** The reasons a reviewer can reject receipt ``id`` with; the customer reads the second line. */
  function rejectReasonsHtml(id, reasons) {
    if (!reasons || !reasons.length) return emptyHtml("دلیلی برای رد تعریف نشده است.");
    return `<p class="muted sm">دلیل را انتخاب کنید؛ خط دوم هر دلیل برای مشتری فرستاده می‌شود.</p>
      <div class="plan-list">${reasons.map((r) => `<button type="button" class="plan-option" data-action="review-reject-with" data-id="${Number(id) || 0}" data-ref="${esc(r.ref)}">
        <span class="plan-meta"><strong dir="auto">${esc(r.title)}</strong><span class="muted sm" dir="auto">${esc(r.customer_text)}</span></span>${icon("chevron", 16)}
      </button>`).join("")}</div>`;
  }

  function loadingHtml(rows) {
    return `<div class="loading" aria-busy="true" aria-label="در حال بارگذاری">${'<div class="skeleton"></div>'.repeat(Number(rows) || 3)}</div>`;
  }

  function emptyHtml(message, cta) {
    return `<div class="empty"><p>${esc(message)}</p>${cta ? `<button type="button" class="btn" data-action="goto" data-view="${esc(cta.view)}">${icon("next", 18)}${esc(cta.label)}</button>` : ""}</div>`;
  }

  /** ``opts.label`` renames the action button; ``opts.code`` is shown small for support. */
  function errorHtml(message, retry, opts) {
    const o = opts || {};
    const label = o.label || "تلاش دوباره";
    const button = retry ? `<button type="button" class="btn ghost sm" data-action="${esc(retry)}">${icon("refresh", 18)}${esc(label)}</button>` : "";
    const code = o.code ? `<p class="error-code" dir="ltr">${esc(o.code)}</p>` : "";
    return `<div class="error-box" role="alert"><p>${esc(message)}</p>${button}${code}</div>`;
  }

  /* ---------- reseller subscription ---------- */

  function capacityText(base, extra, unit) {
    return base || extra ? `${num(base + extra)} ${unit}${extra ? ` (${num(extra)} اضافه)` : ""}` : "نامحدود";
  }

  function resellerUsageHtml(d) {
    const u = d.usage;
    if (!u) return '<p class="muted sm">مصرف فعلی از پنل خوانده نشد.</p>';
    return `<p class="muted sm">مصرف فعلی: ${esc(num(u.users))} کاربر · ${esc(num(u.used_gb))} گیگ</p>`;
  }

  function resellerStatusCardHtml(d) {
    const state = d.status === "active" && !d.unavailable ? "فعال" : "نیازمند تمدید";
    const left = d.days_left === null || d.days_left === undefined ? "بدون انقضا" : `${num(d.days_left)} روز مانده`;
    return `<section class="card" aria-label="وضعیت اشتراک">
      <div class="card-head"><h2 class="card-title">${esc(d.plan_name || "بدون پلن")}</h2>${badge(state, d.unavailable ? "warn" : "ok")}</div>
      <p>${icon("clock", 16)} ${esc(d.is_payg ? "پرداخت به‌ازای مصرف" : left)}</p>
      <p>${icon("svc", 16)} حجم: <bdi>${esc(capacityText(d.base_gb, d.extra_gb, "گیگ"))}</bdi></p>
      <p>${icon("users", 16)} کاربر: <bdi>${esc(capacityText(d.base_users, d.extra_users, "کاربر"))}</bdi></p>
      ${resellerUsageHtml(d)}
    </section>`;
  }

  function resellerPackLabel(p) {
    return [p.gb ? `+${num(p.gb)} گیگ` : "", p.users ? `+${num(p.users)} کاربر` : ""].filter(Boolean).join(" ");
  }

  function resellerPacksHtml(packs) {
    if (!packs || !packs.length) return "";
    return `<section class="card" aria-label="بسته‌های آماده"><h2 class="card-title">بسته‌های آماده</h2>
      <div class="plan-list">${packs.map((p) => `<button type="button" class="plan-option" data-action="res-pack-buy" data-pack="${Number(p.id) || 0}">
        <span class="plan-meta"><strong>${esc(p.name)}</strong><span class="muted sm">${esc(resellerPackLabel(p))}</span>${p.description ? `<span class="muted sm">${esc(p.description)}</span>` : ""}</span>
        <span class="plan-price"><bdi>${esc(money(p.price))}</bdi></span>
      </button>`).join("")}</div></section>`;
  }

  function resellerUnitHtml(title, kind, unitLabel, offer) {
    if (!offer) return "";
    return `<section class="card" aria-label="${esc(title)}"><h2 class="card-title">${esc(title)}</h2>
      <p class="muted sm">نرخ: <bdi>${esc(money(offer.unit_price))}</bdi> برای هر ${esc(unitLabel)}</p>
      <div class="btn-row">${(offer.options || []).map((n) => `<button type="button" class="btn ghost sm" data-action="res-extra-buy" data-kind="${esc(kind)}" data-amount="${Number(n) || 0}">${icon("plus", 18)}${esc(num(n))} ${esc(unitLabel)}</button>`).join("")}</div>
    </section>`;
  }

  /** The reseller's own package: capacity, time, wallet, renewal and the packs they can buy. */
  function resellerSubscriptionHtml(d) {
    const notice = d.unavailable ? `<div class="notice is-warn" role="status"><div class="notice-body"><span>${esc(d.unavailable)}</span></div></div>` : "";
    const renew = d.renew_total !== null && d.renew_total !== undefined && !d.is_payg
      ? `<button type="button" class="btn block" data-action="res-renew">${icon("refresh", 18)} تمدید — <bdi>${esc(money(d.renew_total))}</bdi></button>
        <p class="muted sm">مدت بسته اضافه و مصرف خود ادمین صفر می‌شود؛ مصرف مشتریان شما دست‌نخورده می‌ماند.</p>`
      : (d.renew_note ? `<p class="muted sm">${esc(d.renew_note)}</p>` : "");
    return heroHtml({
      label: "موجودی کیف پول", value: num(d.wallet), unit: core.currency(), aria: "کیف پول",
      footer: `<div class="btn-row"><button type="button" class="btn" data-action="topup">${icon("plus", 20)}شارژ کیف پول</button></div>`,
    }) + notice + resellerStatusCardHtml(d) + (renew ? `<section class="card">${renew}</section>` : "")
      + resellerPacksHtml(d.packs) + resellerUnitHtml("حجم اضافه", "gb", "گیگ", d.unit_gb)
      + resellerUnitHtml("کاربر اضافه", "users", "کاربر", d.unit_users);
  }

  root.PGMini.render = Object.freeze({
    icon, badge, isOnHoldStatus, statusTone, expireDaysLabel, ringHtml, serviceRowHtml, glanceRowHtml,
    brandHeaderHtml, noticeBannerHtml, shortcutsHtml, panelShortcutsHtml, heroHtml,
    attentionCardHtml, serviceDetailHtml, serviceNameFormHtml, freezeSheetHtml, transferSheetHtml, serviceImportFormHtml, safeTelegramLink, ordersHtml, faqHtml, planOptionsHtml, checkoutHtml, buyConfirmHtml, discountedCheckoutHtml,
    customKey, isCustomKey, customFieldRange, customRangeError, customSizeValue, stepCustomSize, customPlanFormHtml, customQuoteHtml, customPayState, customLowBalanceHtml, customCheckoutHtml,
    validServiceName, randomServiceName, giftFormHtml, renewPlansHtml, renewChoicesHtml, renewCategoryHtml,
    renewPreviewHtml, addonPacksHtml, addonPreviewHtml, automationHtml, reservationHtml, reservationConfirmHtml, cancellationHtml, linkResetHtml, linkResetResultHtml, emergencyHtml, emergencyResultHtml, qrHtml, activityHtml,
    backBarHtml, guideListHtml, guideHtml, rewardValueText, clubHtml, rewardCodeHtml, rewardServicePickerHtml, reviewQueueHtml, reviewSheetHtml, rejectReasonsHtml, walletCardHtml, supportHtml, wheelCardHtml, wheelResultHtml, wheelTurnFor, cashbackCardHtml, giftsCardHtml, giftServicePickerHtml, serversHtml, ticketNewFormHtml, ticketThreadHtml, todayCardHtml, deskListHtml, deskThreadHtml, topupFormHtml, topupPayHtml, receiptFormHtml, recentTopupsHtml, statsHtml, attentionListHtml, navHtml, loadingHtml, emptyHtml,
    errorHtml, resellerSubscriptionHtml,
  });
})(typeof window === "object" ? window : globalThis);
