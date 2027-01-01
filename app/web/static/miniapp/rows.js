/* The pieces every Mini App screen is made of (docs/DESIGN_SYSTEM.md, «مینی‌اپ»): icons, the header, the one list row,
   the group with its title outside the card, tabs, shortcut and figure tiles, the ring and the bar of what is left.
   Pure functions that return escaped HTML: no DOM, no network. */
(function (root) {
  "use strict";

  const core = root.PGMini.core;
  const { esc, num, faDigits } = core;

  const STROKE = 'fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"';

  const ICON_PATHS = {
    home: '<path d="M4 10.5 12 4l8 6.5V20a1 1 0 0 1-1 1h-5v-6H10v6H5a1 1 0 0 1-1-1v-9.5z"/>',
    svc: '<path d="m12 3 9 5-9 5-9-5z"/><path d="m3 13 9 5 9-5"/>',
    shop: '<path d="M4 9h16l-1.2 10.2A2 2 0 0 1 16.8 21H7.2a2 2 0 0 1-2-1.8L4 9z"/><path d="M8 9V7a4 4 0 0 1 8 0v2"/>',
    account: '<circle cx="12" cy="8" r="3.2"/><path d="M5 19a7 7 0 0 1 14 0"/>',
    store: '<path d="M4 10v10h16V10"/><path d="M3 10 5 4h14l2 6z"/>',
    gear: '<path d="M18.8 10.3 21.1 10.6v2.8l-2.3.3-.8 1.9 1.4 1.9-2 1.9-1.9-1.4-1.9.8-.3 2.3h-2.8l-.3-2.3-1.9-.8-1.9 1.4-1.9-1.9 1.4-1.9-.8-1.9-2.3-.3v-2.8l2.3-.3.8-1.9-1.4-1.9 1.9-1.9 1.9 1.4 1.9-.8.3-2.3h2.8l.3 2.3 1.9.8 1.9-1.4 1.9 1.9-1.4 1.9z"/><circle cx="12" cy="12" r="3"/>',
    coins: '<ellipse cx="12" cy="6.5" rx="7.5" ry="3"/><path d="M4.5 6.5V12c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3V6.5M4.5 12v5.5c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3V12"/>',
    plans: '<path d="M4 7h16M4 12h16M4 17h10"/><path d="M18 15v4M16 17h4"/>',
    alert: '<path d="M12 4 2.5 20h19z"/><path d="M12 10v4M12 17v.01"/>',
    card: '<rect x="3" y="6" width="18" height="13" rx="2.5"/><path d="M3 10.5h18M7 15h3"/>',
    download: '<path d="M12 4v11"/><path d="M7 10l5 5 5-5"/><path d="M5 20h14"/>',
    activity: '<path d="M3 12h4l3-7 4 14 3-7h4"/>',
    lock: '<rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7.5a4 4 0 0 1 8 0V10"/><path d="M12 14.5v1.5"/>',
    refresh: '<path d="M20 11a8 8 0 0 0-14.5-4.5L4 8"/><path d="M4 4v4h4"/><path d="M4 13a8 8 0 0 0 14.5 4.5L20 16"/><path d="M20 20v-4h-4"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    timer: '<circle cx="12" cy="13" r="7"/><path d="M12 9v4l2.5 1.5M9 3h6"/>',
    auto: '<path d="M20 11a8 8 0 0 0-14.5-4.5L4 8"/><path d="M4 4v4h4"/><path d="M12 8v4l2 2"/>',
    cancel: '<circle cx="12" cy="12" r="9"/><path d="m9 9 6 6M15 9l-6 6"/>',
    chevron: '<path d="m15 6-6 6 6 6"/>',
    shortcut: '<rect x="6" y="2" width="12" height="20" rx="2.5"/><path d="M12 9v6M9 12h6"/>',
    wheel: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2"/><path d="M12 3v7M12 14v7M3 12h7M14 12h7M5.6 5.6l5 5M13.4 13.4l5 5M18.4 5.6l-5 5M10.6 13.4l-5 5"/>',
    // RTL: "back" points right.
    back: '<path d="m9 6 6 6-6 6"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
    close: '<path d="M6 6l12 12M18 6 6 18"/>',
    chat: '<path d="M5 5h14a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H9l-4 4V6a1 1 0 0 1 1-1z"/>',
    gift: '<rect x="3.5" y="8.5" width="17" height="4" rx="1"/><path d="M5 12.5V20h14v-7.5"/><path d="M12 8.5V20"/><path d="M12 8.5C10.5 5.5 7 5.5 7 7.3c0 1.4 3 1.2 5 1.2zM12 8.5c1.5-3 5-3 5-1.2 0 1.4-3 1.2-5 1.2z"/>',
    wallet: '<rect x="3" y="6" width="18" height="13" rx="2.5"/><path d="M16 12.5h5"/>',
    book: '<path d="M3 5h6a3 3 0 0 1 3 3v12a2 2 0 0 0-2-2H3z"/><path d="M21 5h-6a3 3 0 0 0-3 3v12a2 2 0 0 1 2-2h7z"/>',
    headset: '<path d="M4 13a8 8 0 0 1 16 0"/><path d="M4 13h3v6H5a1 1 0 0 1-1-1z"/><path d="M20 13h-3v6h2a1 1 0 0 0 1-1z"/>',
    users: '<circle cx="10" cy="8" r="3.5"/><path d="M3.5 20a6.5 6.5 0 0 1 13 0"/><path d="M15.6 4.8a3.5 3.5 0 0 1 0 6.4"/><path d="M18.2 14.3A6.5 6.5 0 0 1 20.5 20"/>',
    chart: '<path d="M4 19V9M10 19V5M16 19v-7M22 19H2"/>',
    ticket: '<path d="M5 6h14a2 2 0 0 1 2 2v3a2 2 0 0 0 0 4v3a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-3a2 2 0 0 0 0-4V8a2 2 0 0 1 2-2z"/><path d="M12 9v6"/>',
    cart: '<path d="M7 7h13l-1.2 9.2a2 2 0 0 1-2 1.8H9.4a2 2 0 0 1-2-1.7L6 4H3"/><circle cx="10" cy="20" r="1.2"/><circle cx="17" cy="20" r="1.2"/>',
    discounts: '<path d="M19 5 5 19"/><circle cx="7.5" cy="7.5" r="2.2"/><circle cx="16.5" cy="16.5" r="2.2"/>',
    failed: '<path d="M12 9v4M12 16h.01"/><circle cx="12" cy="12" r="9"/>',
    nodes: '<rect x="3" y="4" width="7" height="7" rx="1.5"/><rect x="14" y="4" width="7" height="7" rx="1.5"/><rect x="8.5" y="13" width="7" height="7" rx="1.5"/>',
    receipt: '<path d="M7 4h10a2 2 0 0 1 2 2v14l-3-2-2 2-2-2-2 2-2-2-3 2V6a2 2 0 0 1 2-2z"/><path d="M9 9h6M9 13h4"/>',
    bell: '<path d="M12 4a5 5 0 0 1 5 5v2.2l1.8 3.3H5.2L7 11.2V9a5 5 0 0 1 5-5z"/><path d="M10 18a2 2 0 0 0 4 0"/>',
    pencil: '<path d="M4 20h4l11-11-4-4L4 16v4z"/><path d="M13.5 6.5l4 4"/>',
    help: '<circle cx="12" cy="12" r="9"/><path d="M9.6 9.2a2.5 2.5 0 0 1 4.8 1c0 1.7-2.4 2.2-2.4 3.6"/><path d="M12 17h.01"/>',
    megaphone: '<path d="M4 10v4h3l5 4V6L7 10H4z"/><path d="M16.5 8.5a5 5 0 0 1 0 7M18.8 6.2a8.5 8.5 0 0 1 0 11.6"/>',
    tag: '<path d="M3.5 12.2V5A1.5 1.5 0 0 1 5 3.5h7.2l8.3 8.3a1.5 1.5 0 0 1 0 2.1l-6.6 6.6a1.5 1.5 0 0 1-2.1 0z"/><circle cx="8" cy="8" r="1.4"/>',
    link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
    copy: '<rect x="9" y="9" width="11" height="11" rx="2.5"/><path d="M15 9V6.5A2.5 2.5 0 0 0 12.5 4h-6A2.5 2.5 0 0 0 4 6.5v6A2.5 2.5 0 0 0 6.5 15H9"/>',
    share: '<path d="M12 14.5V3.5M8.5 6.5 12 3l3.5 3.5"/><path d="M8.5 9.5H7a2 2 0 0 0-2 2V18.5a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V11.5a2 2 0 0 0-2-2h-1.5"/>',
    qr: '<path d="M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4z"/><path d="M14 14h2v2h-2zM18 14h2M14 18v2M18 18h2v2"/>',
    check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    more: '<path d="m6 9 6 6 6-6"/>',
    save: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    send: '<path d="M20.5 3.5 3.5 10.6l6.6 2.8 2.8 6.6z"/><path d="M10.1 13.4l4.3-4.3"/>',
    next: '<path d="m15 6-6 6 6 6"/>',
    pause: '<rect x="6.5" y="5" width="3.5" height="14" rx="1"/><rect x="14" y="5" width="3.5" height="14" rx="1"/>',
    play: '<path d="M8 5.5v13a1 1 0 0 0 1.5.9l10-6.5a1 1 0 0 0 0-1.7l-10-6.5A1 1 0 0 0 8 5.5z"/>',
    swap: '<path d="M4 8h13l-3-3M20 16H7l3 3"/>',
    power: '<path d="M12 3v8"/><path d="M6.3 6.8a8 8 0 1 0 11.4 0"/>',
    undo: '<path d="M9 14 4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 0 12h-3"/>',
    key: '<circle cx="8" cy="15.5" r="4.5"/><path d="M11.3 12.2 19.5 4M16 7.5l2.8 2.8M13.4 10.1l1.8 1.8"/>',
    trash: '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4h6v3"/>',
    ban: '<circle cx="12" cy="12" r="9"/><path d="M5.6 5.6l12.8 12.8"/>',
    filter: '<path d="M4 7h16M7 12h10M10 17h4"/>',
    sort: '<path d="m8 9 4-4 4 4M8 15l4 4 4-4"/>',
    shield: '<path d="M12 3 4.5 6.5v5.2c0 4.7 3.2 8 7.5 9.3 4.3-1.3 7.5-4.6 7.5-9.3V6.5L12 3z"/><path d="M9 12l2 2 4-4"/>',
    globe: '<circle cx="12" cy="12" r="8"/><path d="M12 4v16M4 12h16"/>',
    spark: '<path d="M11 3.5l1.9 5.6 5.6 1.9-5.6 1.9L11 18.5l-1.9-5.6L3.5 11l5.6-1.9z"/><path d="M18.5 16v4.5M16.25 18.25h4.5"/>',
    phone: '<rect x="7" y="3" width="10" height="18" rx="2.5"/><path d="M11 18h2"/>',
    reseller: '<circle cx="10" cy="7.5" r="3.4"/><path d="M3.5 19.5a6.5 6.5 0 0 1 10-5.5"/><path d="M18 13l1.1 2.2 2.4.3-1.8 1.7.5 2.4-2.2-1.2-2.2 1.2.5-2.4-1.8-1.7 2.4-.3z"/>',
    loyalty: '<path d="M12 3l2.2 4.5 5 .7-3.6 3.5.9 5L12 14.8 7.5 16.7l.9-5L4.8 8.2l5-.7L12 3z"/>',
    telegram: '<path d="M21 4.5 2.8 11.3c-.9.4-.9 1.6.1 1.9l4.5 1.4 1.7 5.3c.3.8 1.3 1 1.9.4l2.5-2.4 4.6 3.4c.7.5 1.7.1 1.9-.7L23 5.7c.2-.9-.8-1.6-2-1.2z"/><path d="M7.4 14.6 17.5 8l-7.4 7.5"/>',
    server: '<rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01"/>',
    bot: '<rect x="4" y="8" width="16" height="11" rx="2.5"/><path d="M12 8V5H9"/><path d="M2 14h2M20 14h2"/><circle cx="9.5" cy="13.5" r="1.1"/><circle cx="14.5" cy="13.5" r="1.1"/><path d="M9.5 17h5"/>',
    monitor: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
    up: '<path d="M6 15l6-6 6 6"/>',
    down: '<path d="M6 9l6 6 6-6"/>',
    unlock: '<rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7.5a4 4 0 0 1 7.7-1.5"/><path d="M12 14.5v1.5"/>',
    external: '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
  };

  // One colour per kind of section, the same as in the panel's lists.
  const TILE_TONES = {
    home: "orange", receipt: "orange", wheel: "orange", reseller: "orange",
    chat: "blue", ticket: "blue", headset: "blue", users: "blue", book: "blue", pencil: "blue", bot: "blue",
    wallet: "green", coins: "green", card: "green", qr: "green", timer: "green", cart: "green", chart: "green", phone: "green",
    shop: "violet", store: "violet", plans: "violet", spark: "violet",
    gift: "red", megaphone: "red", alert: "red", failed: "red", bell: "red",
    svc: "cyan", activity: "cyan", download: "cyan", nodes: "cyan", server: "cyan", telegram: "cyan",
    tag: "pink", discounts: "pink", loyalty: "pink",
  };

  /** A section's square: white icon on its colour. ``tile``: the icon, or [icon, colour] where the default is taken. */
  function tileHtml(tile) {
    const [name, tone] = Array.isArray(tile) ? tile : [tile, ""];
    return `<span class="row-icon is-${tone || TILE_TONES[name] || "gray"}">${icon(name, 18)}</span>`;
  }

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

  function tagHtml(word, inner, label) {
    const tone = WORD_TONES.has(word.tone) ? ` is-${word.tone}` : "";
    return `<span class="person-tag${tone}${word.kind === "trust" ? " is-trust" : ""}"${label ? ` title="${esc(label)}"` : ""}>${inner}</span>`;
  }

  /**
   * Who the person is, right after the name in a list: the first state (the others are counted), then risk and trust.
   * The same order and shapes as the panel's ``person_tag``.
   */
  function tagsHtml(words) {
    const list = words || [];
    const states = list.filter((w) => w.kind === "state");
    const first = states[0];
    const isBad = !!first && first.tone === "danger";
    return (first ? tagHtml(first, `${esc(first.text)}${states.length > 1 ? ` <bdi>+${num(states.length - 1)}</bdi>` : ""}`, states.map((w) => w.text).join("، ")) : "")
      + list.filter((w) => w.kind === "risk" && !(w.tone === "ok" && isBad)).map((w) => tagHtml(w, esc(w.text))).join("")
      + list.filter((w) => w.kind === "trust").map((w) => tagHtml(w, `${icon("shield", 14)}<span class="visually-hidden">اعتماد </span>${esc(faDigits(w.short))}`)).join("");
  }

  /** All the tags with their whole words, under a name. */
  function tagLineHtml(words) {
    return (words || []).length ? `<span class="person-tags">${words.map((w) => tagHtml(w, esc(faDigits(w.text)))).join("")}</span>` : "";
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

  /** A value of a list: a figure is large with its small unit; a word («تمام شده») alone is small. */
  function amountHtml(amount, unit) {
    return amount ? figureHtml(amount, unit) : `<span class="row-word">${esc(unit || "")}</span>`;
  }

  /**
   * The one row. ``title`` (with its ``tagsHtml`` right after it) and an optional second line, then the value, a state
   * word or a count, and a chevron only when a touch leads on. ``fact`` is a named value (quiet name, strong value)
   * with its label's icon; ``tile`` is a section's coloured square. ``*Html`` arguments are markup the caller escaped.
   */
  function rowHtml(row) {
    const r = row || {};
    const dir = r.dir ? ` dir="${r.dir === "ltr" ? "ltr" : "auto"}"` : "";
    const sub = r.subHtml || (r.sub ? esc(r.sub) : "");
    const word = r.word ? badge(r.word, r.wordTone) : "";
    const value = r.valueHtml || (r.value === undefined || r.value === "" ? "" : esc(r.value));
    const tone = WORD_TONES.has(r.valueTone) || r.valueTone === "muted" ? ` is-${r.valueTone}` : "";
    const end = `${value ? `<span class="row-value${tone}">${value}</span>` : ""}${word}`;
    const lead = r.tile ? tileHtml(r.tile) : r.fact ? factIcon(r.title) : "";
    const body = `${lead}
      <span class="row-text"><span class="row-name"><span class="row-title"${dir}>${r.titleHtml || esc(r.title)}</span>${r.tagsHtml ? `<span class="row-tags">${r.tagsHtml}</span>` : ""}</span>${sub ? `<span class="row-sub">${sub}</span>` : ""}</span>
      ${end || r.endHtml ? `<span class="row-end">${end}${r.endHtml || ""}</span>` : ""}${countHtml(r.count)}`;
    const cls = `list-row${sub ? " is-two" : ""}${r.fact ? " is-fact" : ""}${r.tile ? " has-tile" : ""}${r.danger ? " is-danger" : ""}`;
    if (!r.action) return `<div class="${cls}">${body}</div>`;
    return `<button type="button" class="${cls}" data-action="${esc(r.action)}"${attrText(r.attrs)}>${body}${icon(r.goIcon || "chevron", 16)}</button>`;
  }

  /** The switch of a row; it moves only after the server's answer. */
  function switchHtml({ on, action, attrs, labelledby, disabled }) {
    return `<button type="button" class="switch" role="switch" aria-checked="${!!on}" aria-labelledby="${esc(labelledby)}" data-action="${esc(action)}"${attrText(attrs)}${disabled ? " disabled" : ""}><span class="switch-track"><span class="switch-thumb"></span></span></button>`;
  }

  /** A setting with its switch; ``id`` names the row for the switch's label. */
  function switchRowHtml({ id, title, on, action, attrs }) {
    return `<div class="list-row switch-row"><span class="row-text"><span class="row-title" id="${esc(id)}">${esc(title)}</span></span>${switchHtml({ on, action, attrs, labelledby: id })}</div>`;
  }

  /** Rows under their small title, which sits outside the card; no rows, no group. */
  function listHtml(title, rows, label, toolHtml) {
    const body = Array.isArray(rows) ? rows.filter(Boolean).join("") : rows;
    if (!body) return "";
    return groupHtml(title, `<div class="card list-card">${body}</div>`, label, toolHtml);
  }

  /** Any content under its small title; ``toolHtml`` is a ``toolHtml`` capsule at the title's end. */
  function groupHtml(title, inner, label, tool) {
    const heading = title ? `<h2 class="group-title">${esc(title)}</h2>` : "";
    const head = tool ? `<div class="group-head">${heading || "<span></span>"}${tool}</div>` : heading;
    return `<section class="group" aria-label="${esc(label || title)}">${head}${inner}</section>`;
  }

  /** How many a list holds, over it; ``tool`` is a ``toolHtml`` capsule at the line's end. */
  function countLineHtml(text, tool) {
    return `<div class="group-head count-line"><h2 class="group-title">${esc(text)}</h2>${tool || ""}</div>`;
  }

  /** The small neutral capsule beside a group's title or inside a notice. */
  function toolHtml(label, action, { iconName, attrs } = {}) {
    return `<button type="button" class="btn ghost sm" data-action="${esc(action)}"${attrText(attrs)}>${iconName ? icon(iconName, 16) : ""}${esc(label)}</button>`;
  }

  /**
   * The header of every screen: the title's capsule, which is the way back too on a screen below a tab (``back`` is
   * where it leads) with the ``iconName`` of an area, and round buttons beside it. ``startHtml`` and ``endHtml`` are ``headButtonHtml`` buttons.
   */
  function headHtml({ title, dir, caption, logoHtml, iconName, back, startHtml, endHtml }) {
    const name = `<bdi${dir ? ` dir="${dir === "ltr" ? "ltr" : "auto"}"` : ""}>${esc(title)}</bdi>`;
    const heading = back
      ? `<h1><button type="button" class="back-link" data-action="back">${icon("back", 21)}${name}<span class="visually-hidden">، بازگشت به ${esc(back)}</span></button></h1>`
      : `<h1>${iconName ? icon(iconName, 21) : ""}${name}</h1>`;
    return `<header class="view-head">${startHtml || ""}
      <div class="head-title">${logoHtml || ""}${caption ? `<span class="muted sm">${esc(caption)}</span>` : ""}${heading}</div>
      ${endHtml ? `<span class="head-end">${endHtml}</span>` : ""}
    </header>`;
  }

  /** A round button of the header, with the red count of what waits behind it. */
  function headButtonHtml(iconName, label, action, { attrs, count } = {}) {
    return `<button type="button" class="head-btn" data-action="${esc(action)}"${attrText(attrs)} aria-label="${esc(label)}">${icon(iconName, 21)}${countHtml(count, "head-count")}</button>`;
  }

  /** The panel's capsule strip. ``items``: [{ id, label, count }]; a touch runs ``action`` with ``data-tab``. */
  function tabsHtml(items, active, action, label) {
    return `<div class="seg" role="group" aria-label="${esc(label)}">${items.map((item) =>
      `<button type="button" data-action="${esc(action)}" data-tab="${esc(item.id)}" aria-pressed="${item.id === active}">${esc(item.label)}${countHtml(item.count)}</button>`).join("")}</div>`;
  }

  /** The search of a list and, beside it, the button of its filter. ``filter``: { label, action }. */
  function searchHtml({ name, value, label, filter }) {
    const field = `<label class="search-field">${icon("search", 18)}<span class="visually-hidden">${esc(label)}</span>
      <input type="search" data-input="staff-search" data-list="${esc(name)}" maxlength="64" placeholder="${esc(label)}" value="${esc(value || "")}" autocomplete="off" dir="auto"></label>`;
    if (!filter) return field;
    return `<div class="list-tools">${field}<button type="button" class="filter-btn" data-action="${esc(filter.action)}" aria-label="فیلتر: ${esc(filter.label)}">${icon("filter", 18)}${esc(filter.label)}</button></div>`;
  }

  /**
   * One of several that a button under the card confirms: every row starts with the circle of a purchase (``plan-card``).
   * ``items``: { value, label, dir, valueHtml }. With ``action`` a row is a button that runs it with ``data-<attr>``;
   * with ``name`` it is a form's radio.
   */
  function pickRowsHtml(items, current, { action, attr, name }) {
    return (items || []).map((item) => {
      const on = String(item.value) === String(current);
      const text = `<span class="row-text"><span class="row-title"${item.dir ? ` dir="${item.dir === "ltr" ? "ltr" : "auto"}"` : ""}>${esc(item.label)}</span></span>${item.valueHtml ? `<span class="row-end"><span class="row-value">${item.valueHtml}</span></span>` : ""}`;
      if (action) return `<button type="button" class="list-row pick-row" role="radio" aria-checked="${on}" data-action="${esc(action)}" data-${esc(attr)}="${esc(item.value)}"><span class="pick-mark" aria-hidden="true"></span>${text}</button>`;
      return `<label class="list-row pick-row"><input type="radio" name="${esc(name)}" value="${esc(item.value)}"${on ? " checked" : ""}>${text}</label>`;
    }).join("");
  }

  /** One or several of a list, as rows; what is chosen (``current``: an id or a list of ids) has the check. ``items``: { id, label, count }. */
  function choicesHtml(title, items, current, action) {
    const chosen = [].concat(current).map(String);
    return listHtml(title, (items || []).map((item) => {
      const on = chosen.includes(String(item.id));
      return `<button type="button" class="list-row choice-row" data-action="${esc(action)}" data-id="${esc(item.id)}" aria-pressed="${on}"><span class="row-text"><span class="row-title">${esc(item.label)}</span></span>${item.count == null ? "" : `<span class="row-end"><span class="row-value">${num(item.count)}</span></span>`}${on ? icon("check", 18) : ""}</button>`;
    }), title || "گزینه‌ها");
  }

  // Four in a row; five or six stand in threes, so no row is left with one or two.
  const TILE_COLUMNS = { 5: 3, 6: 3, 7: 4, 8: 4 };

  /** Things to do, each a coloured square over its name. ``items``: { label, tile, action, attrs, count }. */
  function shortcutsHtml(items, label) {
    const shown = (items || []).filter(Boolean);
    if (!shown.length) return "";
    const columns = TILE_COLUMNS[shown.length];
    return `<div class="tiles"${columns ? ` data-cols="${columns}"` : ""} role="group" aria-label="${esc(label || "میان‌بر")}">${shown.map((item) =>
      `<button type="button" class="tile" data-action="${esc(item.action)}"${attrText(item.attrs)}>${tileHtml(item.tile)}<span>${esc(item.label)}</span>${countHtml(item.count)}</button>`).join("")}</div>`;
  }

  // Digits that fit a half-width tile or a ring at the big size; longer figures step down, never wrap or spill.
  const FIGURE_FITS = 6;
  const FIGURE_FITS_SMALL = 10;

  function figureClass(text, fits, fitsSmall) {
    const length = String(text).length;
    return length > fitsSmall ? " is-long" : length > fits ? " is-mid" : "";
  }

  /** A figure in its own small card: what it is, the number, one quiet line. ``items``: { label, value, unit, sub, action, attrs }. */
  function figuresHtml(items, label) {
    const shown = (items || []).filter(Boolean);
    if (!shown.length) return "";
    return `<div class="figures" role="group" aria-label="${esc(label)}">${shown.map((item) => {
      const inner = `<span class="figure-label">${esc(item.label)}</span><strong class="figure-value${figureClass(item.value, FIGURE_FITS, FIGURE_FITS_SMALL)}">${figureHtml(item.value, item.unit)}</strong><span class="figure-sub">${esc(item.sub || "")}</span>`;
      return item.action ? `<button type="button" class="figure" data-action="${esc(item.action)}"${attrText(item.attrs)}>${inner}</button>` : `<div class="figure">${inner}</div>`;
    }).join("")}</div>`;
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

  const RING_LENGTH = 100;

  /**
   * What is left as a ring that empties, with the figure in it. ``pct`` null is a full ring (nothing to run out of);
   * zero leaves the empty track.
   */
  function ringHtml(label, text, pct, tone) {
    const [figure, unit] = splitAmount(faDigits(text));
    const known = pct !== null && pct !== undefined && Number.isFinite(Number(pct));
    const left = known ? Math.max(0, Math.min(RING_LENGTH, Number(pct))) : RING_LENGTH;
    const arc = left > 0
      ? `<circle class="ring-left" cx="64" cy="64" r="58.5" pathLength="${RING_LENGTH}" stroke-dasharray="${left.toFixed(0)} ${RING_LENGTH}"/>` : "";
    return `<span class="ring${WORD_TONES.has(tone) ? " is-" + tone : ""}"><span class="ring-dial"><svg viewBox="0 0 128 128" aria-hidden="true" focusable="false"><circle cx="64" cy="64" r="58.5"/>${arc}</svg>
      <span class="ring-words"><strong class="${figureClass(figure, 4, 6).trim()}"><bdi>${esc(figure)}</bdi></strong>${unit ? `<small>${esc(unit)}</small>` : ""}</span></span><span class="ring-label">${esc(label)}</span></span>`;
  }

  const WEEK = 7;

  /** Days as columns, today in the brand colour. ``days``: [{ weekday, revenue }]; more than a week has no letters. */
  function weekChartHtml(days, label) {
    const list = days || [];
    const top = Math.max(0, ...list.map((d) => Number(d.revenue) || 0));
    if (!top) return "";
    const isWeek = list.length <= WEEK;
    const columns = list.map((d, i) => {
      const height = Math.max(4, Math.round((72 * (Number(d.revenue) || 0)) / top));
      return `<span class="week-day${i === list.length - 1 ? " is-today" : ""}"><span class="week-plot"><i style="height:${height}px"></i></span>${isWeek ? esc(String(d.weekday || "").charAt(0)) : ""}</span>`;
    }).join("");
    const words = list.map((d) => `${d.weekday} ${core.money(d.revenue)}`).join("، ");
    return `<span class="week${isWeek ? "" : " is-long"}" role="img" aria-label="${esc(`${label}: ${words}`)}">${columns}</span>`;
  }

  /** «۲۲ از ۳۰ گیگ» as its figure and the rest; a text without a figure stays whole. */
  function splitAmount(text) {
    const match = /^([۰-۹٫٬]+)\s+(.+)$/.exec(String(text || ""));
    return match ? [match[1], match[2]] : [String(text || ""), ""];
  }

  const PART_TONES = ["blue", "green", "orange", "violet"];

  /**
   * A figure and what it is made of, the panel's ``share_card`` (DESIGN_SYSTEM.md §6-9): the number, one bar with the share of
   * each part, and a row for each in the colour of its piece. ``parts``: { icon, title, sub, valueHtml, weight }.
   */
  function shareHtml(title, side, valueHtml, parts) {
    const shown = (parts || []).map((part, i) => ({ ...part, tone: PART_TONES[i] || "gray", weight: Math.max(0, Number(part.weight) || 0) }));
    if (!shown.length) return "";
    const whole = shown.reduce((sum, part) => sum + part.weight, 0);
    const pieces = shown.filter((part) => part.weight);
    const words = pieces.map((part) => `${part.title} ${num(Math.round((100 * part.weight) / whole))}٪`).join("، ");
    const bar = pieces.length ? `<span class="share-bar" role="img" aria-label="${esc(`سهم هر بخش: ${words}`)}">${pieces.map((part) => `<i class="is-${part.tone}" style="--w:${part.weight}"></i>`).join("")}</span>` : "";
    return `<section class="card list-card share-card" aria-label="${esc(title)}">
      <div class="share-top"><span class="sales-head"><span class="card-title">${esc(title)}</span>${side ? `<span class="muted sm">${esc(side)}</span>` : ""}</span><strong class="hero">${valueHtml}</strong>${bar}</div>
      ${shown.map((part) => rowHtml({ tile: [part.icon, part.tone], title: part.title, sub: part.sub, valueHtml: part.valueHtml })).join("")}</section>`;
  }

  root.PGMini.rows = Object.freeze({
    icon, factIcon, badge, tagsHtml, tagLineHtml, searchHtml, choicesHtml, pickRowsHtml, countHtml, countLineHtml, figureHtml, amountHtml, moneyHtml, rowHtml, tileHtml, listHtml, groupHtml, toolHtml, headHtml, headButtonHtml,
    tabsHtml, shortcutsHtml, figuresHtml, switchHtml, switchRowHtml, whoHtml, stateHtml, leftBarHtml, ringHtml, weekChartHtml, shareHtml, splitAmount,
  });
})(typeof window === "object" ? window : globalThis);
