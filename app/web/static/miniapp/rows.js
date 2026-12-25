/* The pieces every Mini App screen is made of (docs/DESIGN_SYSTEM.md, «مینی‌اپ»): icons, the one list row, the
   group with its title outside the card, a coloured state word and the bar of what is left. Pure functions that
   return escaped HTML: no DOM, no network. */
(function (root) {
  "use strict";

  const core = root.PGMini.core;
  const { esc, num, faDigits } = core;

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

  function icon(name, size) {
    const s = Number(size) || 20;
    return `<svg aria-hidden="true" focusable="false" width="${s}" height="${s}" viewBox="0 0 24 24" ${STROKE}>${ICON_PATHS[name] || ICON_PATHS.home}</svg>`;
  }

  /** The quiet icon of a label in a details list (fact-icons.js); the same drawings as in the panel. */
  function factIcon(label) {
    return root.FactIcons ? root.FactIcons.svgFor(label) : "";
  }

  const WORD_TONES = new Set(["ok", "warn", "danger"]);
  const BADGE_MAX = 99;

  /** The state of a thing: a word in its colour, never a capsule. */
  function badge(text, tone) {
    return `<span class="badge${WORD_TONES.has(tone) ? " is-" + tone : ""}">${esc(text)}</span>`;
  }

  /** A red count that asks for work («۳», or «۹۹+»); nothing for zero or a bad value. */
  function countHtml(count, className = "count") {
    const n = Math.floor(Number(count));
    if (!Number.isFinite(n) || n <= 0) return "";
    const text = n > BADGE_MAX ? num(BADGE_MAX) + "+" : num(n);
    return `<span class="${className}" aria-hidden="true">${esc(text)}</span><span class="visually-hidden">، ${esc(text)} مورد</span>`;
  }

  function attrText(attrs) {
    return Object.entries(attrs || {}).map(([key, value]) => ` data-${esc(key)}="${esc(value)}"`).join("");
  }

  /** A figure and its unit; the unit is small and quiet («۲۵٬۰۰۰ تومان»). */
  function figureHtml(value, unit) {
    return `<bdi>${esc(value)}</bdi>${unit ? `\u00a0<small>${esc(unit)}</small>` : ""}`;
  }

  /** An amount of money as a figure; a figure alone reads faster than «۲۵٬۰۰۰ تومان» in one weight. */
  function moneyHtml(amount) {
    return figureHtml(num(amount), core.currency());
  }

  /**
   * The one row. ``title`` with an optional second line, then the value, a state word or a count, and a chevron only
   * when a touch leads on. ``fact`` is a named value (quiet name, strong value) with its label's icon; ``mark`` gives
   * that icon to a row beside them; ``tile`` is a section's coloured
   * square: its icon, or [icon, "warn"] for work that waits. ``*Html`` arguments are markup the caller escaped.
   */
  function rowHtml(row) {
    const r = row || {};
    const [tileIcon, tileTone] = Array.isArray(r.tile) ? r.tile : [r.tile, ""];
    const dir = r.dir ? ` dir="${r.dir === "ltr" ? "ltr" : "auto"}"` : "";
    const sub = r.subHtml || (r.sub ? esc(r.sub) : "");
    const word = r.word ? badge(r.word, r.wordTone) : "";
    const value = r.valueHtml || (r.value === undefined || r.value === "" ? "" : esc(r.value));
    const tone = WORD_TONES.has(r.valueTone) ? ` is-${r.valueTone}` : "";
    const end = `${value ? `<span class="row-value${tone}">${value}</span>` : ""}${word}`;
    const body = `${tileIcon ? `<span class="row-icon${tileTone === "warn" ? " is-warn" : ""}">${icon(tileIcon, 18)}</span>` : r.fact || r.mark ? factIcon(r.title) : ""}
      <span class="row-text"><span class="row-title"${dir}>${r.titleHtml || esc(r.title)}</span>${sub ? `<span class="row-sub">${sub}</span>` : ""}</span>
      ${end || r.endHtml ? `<span class="row-end">${end}${r.endHtml || ""}</span>` : ""}${countHtml(r.count)}`;
    const cls = `list-row${sub ? " is-two" : ""}${r.fact ? " is-fact" : ""}${tileIcon ? " has-tile" : ""}${r.danger ? " is-danger" : ""}`;
    if (!r.action) return `<div class="${cls}">${body}</div>`;
    return `<button type="button" class="${cls}" data-action="${esc(r.action)}"${attrText(r.attrs)}>${body}${r.goIcon ? icon(r.goIcon, 18) : icon("chevron", 16)}</button>`;
  }

  /** Rows under their small title, which sits outside the card; no rows, no group. */
  function listHtml(title, rows, label) {
    const body = Array.isArray(rows) ? rows.filter(Boolean).join("") : rows;
    if (!body) return "";
    return groupHtml(title, `<div class="card list-card">${body}</div>`, label);
  }

  /** Any content under its small title. */
  function groupHtml(title, inner, label) {
    return `<section class="group" aria-label="${esc(label || title)}">${title ? `<h2 class="group-title">${esc(title)}</h2>` : ""}${inner}</section>`;
  }

  /** The name of whoever or whatever the screen is about, with one quiet line under it. */
  function whoHtml(title, { dir, subHtml, sub } = {}) {
    const line = subHtml || (sub ? esc(sub) : "");
    return `<div class="who"><h1${dir ? ` dir="${dir === "ltr" ? "ltr" : "auto"}"` : ""}>${esc(title)}</h1>${line ? `<p>${line}</p>` : ""}</div>`;
  }

  /** «فعال» with its dot, under a name: the only place the usual state is written. */
  function stateHtml(text, tone) {
    return `<span class="state${WORD_TONES.has(tone) ? " is-" + tone : ""}"><i aria-hidden="true"></i>${esc(text)}</span>`;
  }

  /** What is left as a figure and a bar that empties; without ``pct`` there is only the figure. */
  function leftBarHtml(label, text, pct, tone) {
    const [amount, rest] = splitAmount(faDigits(text));
    const known = pct !== null && pct !== undefined && Number.isFinite(Number(pct));
    const width = known ? Math.max(0, Math.min(100, Number(pct))) : 0;
    const bar = known
      ? `<span class="left-bar${WORD_TONES.has(tone) ? " is-" + tone : ""}" aria-hidden="true"><i style="width:${width.toFixed(0)}%"></i></span>` : "";
    return `<span class="left"><span class="left-line"><span>${esc(label)}</span><strong><bdi>${esc(amount)}</bdi>${rest ? ` <small>${esc(rest)}</small>` : ""}</strong></span>${bar}</span>`;
  }

  /** «۲۲ از ۳۰ گیگ» as its figure and the rest; a text without a figure stays whole. */
  function splitAmount(text) {
    const match = /^([۰-۹٫٬]+)\s+(.+)$/.exec(String(text || ""));
    return match ? [match[1], match[2]] : [String(text || ""), ""];
  }

  root.PGMini.rows = Object.freeze({
    icon, factIcon, badge, countHtml, figureHtml, moneyHtml, rowHtml, listHtml, groupHtml, whoHtml, stateHtml, leftBarHtml, splitAmount,
  });
})(typeof window === "object" ? window : globalThis);
