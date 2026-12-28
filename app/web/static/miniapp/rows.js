/* The pieces every Mini App screen is made of (docs/DESIGN_SYSTEM.md, «مینی‌اپ»): icons, the header, the one list row,
   the group with its title outside the card, tabs, shortcut and figure tiles, the ring and the bar of what is left.
   Pure functions that return escaped HTML: no DOM, no network. */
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
    gear: '<path d="M18.8 10.3 21.1 10.6v2.8l-2.3.3-.8 1.9 1.4 1.9-2 1.9-1.9-1.4-1.9.8-.3 2.3h-2.8l-.3-2.3-1.9-.8-1.9 1.4-1.9-1.9 1.4-1.9-.8-1.9-2.3-.3v-2.8l2.3-.3.8-1.9-1.4-1.9 1.9-1.9 1.9 1.4 1.9-.8.3-2.3h2.8l.3 2.3 1.9.8 1.9-1.4 1.9 1.9-1.4 1.9z"/><circle cx="12" cy="12" r="3"/>',
    coins: '<ellipse cx="12" cy="6.5" rx="7.5" ry="3"/><path d="M4.5 6.5V12c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3V6.5M4.5 12v5.5c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3V12"/>',
    plans: '<path d="M4 7h16M4 12h16M4 17h10"/><path d="M18 15v4M16 17h4"/>',
    alert: '<path d="M12 4 2.5 20h19z"/><path d="M12 10v4M12 17v.01"/>',
    card: '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M3 10h18M7 15h4"/>',
    download: '<path d="M12 4v11M8 11l4 4 4-4"/><path d="M5 19h14"/>',
    activity: '<path d="M3 12h4l3-7 4 14 3-7h4"/>',
    lock: '<rect x="5" y="11" width="14" height="9" rx="2.5"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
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
    chart: '<path d="M4 19V9M10 19V5M16 19v-7M22 19H2"/>',
    ticket: '<path d="M5 6h14a2 2 0 0 1 2 2v3a2 2 0 0 0 0 4v3a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-3a2 2 0 0 0 0-4V8a2 2 0 0 1 2-2z"/><path d="M12 9v6"/>',
    cart: '<path d="M7 7h13l-1.2 9.2a2 2 0 0 1-2 1.8H9.4a2 2 0 0 1-2-1.7L6 4H3"/><circle cx="10" cy="20" r="1.2"/><circle cx="17" cy="20" r="1.2"/>',
    discounts: '<path d="M19 5 5 19"/><circle cx="7.5" cy="7.5" r="2.2"/><circle cx="16.5" cy="16.5" r="2.2"/>',
    failed: '<path d="M12 9v4M12 16h.01"/><circle cx="12" cy="12" r="9"/>',
    nodes: '<rect x="3" y="4" width="7" height="7" rx="1.5"/><rect x="14" y="4" width="7" height="7" rx="1.5"/><rect x="8.5" y="13" width="7" height="7" rx="1.5"/>',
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
    power: '<path d="M12 3v8"/><path d="M6.3 6.8a8 8 0 1 0 11.4 0"/>',
    undo: '<path d="M9 14 4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 0 12h-3"/>',
    key: '<circle cx="8" cy="15" r="4"/><path d="m11 12 8-8M16 7l3 3"/>',
    trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
    ban: '<circle cx="12" cy="12" r="9"/><path d="M5.6 5.6l12.8 12.8"/>',
    filter: '<path d="M4 7h16M7 12h10M10 17h4"/>',
    sort: '<path d="m8 9 4-4 4 4M8 15l4 4 4-4"/>',
    shield: '<path d="M12 3 5 6v5c0 5 3 8 7 10 4-2 7-5 7-10V6z"/><path d="m9 12 2 2 4-4"/>',
    globe: '<circle cx="12" cy="12" r="8"/><path d="M12 4v16M4 12h16"/>',
    spark: '<path d="M11 3.5l1.9 5.6 5.6 1.9-5.6 1.9L11 18.5l-1.9-5.6L3.5 11l5.6-1.9z"/><path d="M18.5 16v4.5M16.25 18.25h4.5"/>',
    external: '<path d="M14 4h6v6M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
  };

  // One colour per kind of section, the same as in the panel's lists.
  const TILE_TONES = {
    home: "orange", receipt: "orange", wheel: "orange",
    chat: "blue", ticket: "blue", headset: "blue", users: "blue", book: "blue", pencil: "blue",
    wallet: "green", coins: "green", card: "green", qr: "green", timer: "green", cart: "green", chart: "green",
    shop: "violet", store: "violet", plans: "violet",
    gift: "red", megaphone: "red", alert: "red", failed: "red",
    svc: "cyan", activity: "cyan", download: "cyan", nodes: "cyan",
    tag: "pink", discounts: "pink",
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
  function switchHtml({ on, action, attrs, labelledby }) {
    return `<button type="button" class="switch" role="switch" aria-checked="${!!on}" aria-labelledby="${esc(labelledby)}" data-action="${esc(action)}"${attrText(attrs)}><span class="switch-track"><span class="switch-thumb"></span></span></button>`;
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

  /** One of several, as rows; the chosen one has the check. ``items``: { id, label, count }. */
  function choicesHtml(title, items, current, action) {
    return listHtml(title, (items || []).map((item) => {
      const on = String(item.id) === String(current);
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
    icon, factIcon, badge, tagsHtml, tagLineHtml, searchHtml, choicesHtml, countHtml, countLineHtml, figureHtml, amountHtml, moneyHtml, rowHtml, tileHtml, listHtml, groupHtml, toolHtml, headHtml, headButtonHtml,
    tabsHtml, shortcutsHtml, figuresHtml, switchHtml, switchRowHtml, whoHtml, stateHtml, leftBarHtml, ringHtml, weekChartHtml, shareHtml, splitAmount,
  });
})(typeof window === "object" ? window : globalThis);
