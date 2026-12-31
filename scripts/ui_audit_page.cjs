'use strict';
/* The measurements of scripts/ui_audit.cjs, run inside the page. Every number comes from docs/DESIGN_SYSTEM.md §1, §2
   and §4; what is measured is the box the browser drew, never the stylesheet. Each function is self-contained because
   Playwright sends its source to the page. Returns [{rule, text}]. */

/** Sizes, gaps, radii, fonts, spills and scroll of what is open now: the front window, or else the page. */
function measureLayout() {
  const FONTS = [12, 13, 15, 16, 17, 22, 28, 34, 64], RADII = [8, 10, 22, 28, 36], HEIGHTS = [34, 46, 50, 54];
  // A button that is a row of a card or of the «⋯» window has at least the height of such a row.
  const CARD_ROW = 48;
  // A button at the foot of a card's box (card_row_act) is a button, not a row.
  const isCardRow = (el) => Boolean(el.closest('.card-rows')) && !el.closest('.card-row-act');
  const HEAD_GAP = 12, CARD_GAP = 20, CARD_PAD = 16, ROW_GAP = 16, FOLD_ROW = 70;
  const found = new Map();
  const rect = (el) => el.getBoundingClientRect();
  const css = (el) => getComputedStyle(el);
  const label = (el) => {
    const words = (el.getAttribute('aria-label') || el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 24);
    const names = String(el.className.baseVal ?? el.className).split(' ').filter(Boolean).slice(0, 3).join('.');
    return `${el.tagName.toLowerCase()}${names ? '.' + names : ''} «${words}»`;
  };
  const add = (rule, text, el) => { const line = `${text} ${el ? label(el) : ''}`.trim(); found.set(rule + line, { rule, text: line }); };
  const FIELD_PAD = 16, FIELD_NAME_GAP = 5;
  const shown = (el) => {
    const box = rect(el);
    return box.width > 2 && box.height > 2 && el.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  };
  const windowOpen = [...document.querySelectorAll('.ui-modal.open')].filter(shown).pop();
  const root = windowOpen || document.querySelector('#main') || document.body;
  const ownText = (el) => [...el.childNodes].some((node) => node.nodeType === 3 && node.data.trim());
  const textBoxes = (el) => {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT), boxes = [];
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!node.data.trim() || !shown(node.parentElement)) continue;
      const range = document.createRange(); range.selectNodeContents(node);
      boxes.push(...[...range.getClientRects()].filter((box) => box.height > 0 && box.width > 0));
    }
    return boxes;
  };
  const all = [...root.querySelectorAll('*')].filter((el) => !el.closest('svg, .sr-only, [data-audit-skip]') && shown(el));

  // Horizontal scroll: of the page, and of the open window.
  const wide = document.documentElement.scrollWidth - innerWidth;
  if (wide > 0) add('SCROLL', `page ${wide}px wider than the screen`);
  for (const el of all) {
    const style = css(el), box = rect(el);
    if (el.matches('.ui-modal-scroll, .card, .table-wrap') && el.scrollWidth > el.clientWidth + 1 && style.overflowX !== 'visible') {
      add('SCROLL', `${el.scrollWidth - el.clientWidth}px`, el);
    }
    if (ownText(el)) {
      const size = parseFloat(style.fontSize);
      // Words of size 0 are the name of a circle, for a screen reader only.
      if (size > 0 && !FONTS.some((font) => Math.abs(font - size) < 0.1)) add('FONT', `${size}px`, el);
    }
    const radius = parseFloat(style.borderTopLeftRadius), short = Math.min(box.width, box.height);
    const painted = !/rgba\(0, 0, 0, 0\)|transparent/.test(style.backgroundColor) || parseFloat(style.borderTopWidth) > 0;
    const capsule = style.borderTopLeftRadius.includes('%') || radius >= short / 2 - 1;
    if (painted && radius > 0 && short >= 20 && !capsule && !RADII.includes(radius)) add('RADIUS', `${radius}px`, el);
  }

  // Buttons and fields: height, the whole label on one line inside the button, centred.
  const controls = all.filter((el) => el.matches('.btn, .icon-btn, .ui-select-toggle, .section-tabs a, input:not([type=checkbox], [type=radio], [type=hidden], [type=range], [type=file], [type=color]), select'));
  for (const el of controls) {
    const box = rect(el), style = css(el);
    if (isCardRow(el) ? box.height < CARD_ROW - 1 : el.matches('.btn, .icon-btn, input, .ui-select-toggle') && !HEIGHTS.some((height) => Math.abs(height - box.height) <= 1)) {
      add('HEIGHT', `${box.height.toFixed(0)}px`, el);
    }
    if (el.matches('input, select')) continue;
    const texts = textBoxes(el), trimmed = [el, ...el.querySelectorAll('*')].some((part) => !['none', undefined, ''].includes(css(part).textBoxTrim));
    if (!texts.length) continue;
    const left = Math.min(...texts.map((b) => b.left)), right = Math.max(...texts.map((b) => b.right));
    const top = Math.min(...texts.map((b) => b.top)), bottom = Math.max(...texts.map((b) => b.bottom));
    const over = Math.max(box.left - left, right - box.right, el.matches('.btn') ? el.scrollWidth - el.clientWidth : 0);
    if (over > 1 && !el.matches('.ui-select-toggle')) add('LABEL', `${over.toFixed(0)}px outside`, el);
    if (el.matches('.btn') && bottom - top > parseFloat(style.fontSize) * 2.2) add('LABEL', 'on two lines', el);
    else if (!trimmed && bottom - top < parseFloat(style.fontSize) * 1.9 && Math.abs((top + bottom) / 2 - (box.top + box.bottom) / 2) > 1.6) {
      add('CENTRE', `${((top + bottom) / 2 - (box.top + box.bottom) / 2).toFixed(1)}px`, el);
    }
  }
  // A word broken in the middle, in any button.
  for (const el of all.filter((item) => item.closest('button, .btn') && !item.closest('bdi') && ownText(item) && !/\s/.test(item.textContent.trim()))) {
    if (new Set(textBoxes(el).map((box) => Math.round(box.top))).size > 1) add('LABEL', 'broken inside a word', el);
  }
  for (const el of all) { // controls that share a row share its height
    if (!/flex|grid/.test(css(el).display)) continue;
    const row = [...el.children].filter((child) => controls.includes(child) && !child.matches('.icon-btn'));
    const first = row[0] && rect(row[0]);
    for (const other of row.slice(1)) {
      const box = rect(other), shared = Math.min(first.bottom, box.bottom) - Math.max(first.top, box.top);
      if (shared > 0.5 * Math.min(first.height, box.height) && Math.abs(first.height - box.height) > 2) add('ROW', `${first.height.toFixed(0)} beside ${box.height.toFixed(0)}`, other);
    }
  }

  // Cards: 20 to the next one, 16 inside, and nothing reaching past the edge.
  const cards = all.filter((el) => el.matches('.card, .settings-card, .stat') && !el.closest('.ui-modal-head') && parseFloat(css(el).borderTopLeftRadius) >= 20);
  for (const card of cards) {
    const style = css(card), box = rect(card);
    const pads = [style.paddingInlineStart, style.paddingInlineEnd].map(parseFloat);
    if (!card.matches('.stat') && pads.some((pad) => pad !== 0 && Math.abs(pad - CARD_PAD) > 0.6)) add('PAD', pads.join('/'), card);
    for (const child of card.querySelectorAll('*')) {
      if (!shown(child) || child.closest('svg, .sr-only') || css(child).position === 'absolute') continue;
      const out = Math.max(box.left - rect(child).left, rect(child).right - box.right);
      let clip = child.parentElement;
      while (clip !== card && css(clip).overflowX === 'visible') clip = clip.parentElement;
      if (out > 1 && clip === card) { add('OUTSIDE', `${out.toFixed(0)}px past its card`, child); break; }
    }
    if (cards.some((other) => other !== card && other.contains(card))) continue;
    let next = null;
    for (const other of cards) {
      if (other === card || other.contains(card) || card.contains(other) || other.parentElement !== card.parentElement) continue;
      const near = rect(other), beside = Math.min(box.right, near.right) - Math.max(box.left, near.left);
      const gap = beside > 1 ? near.top - box.bottom : Math.min(box.bottom, near.bottom) - Math.max(box.top, near.top) > 1 ? Math.max(near.left - box.right, box.left - near.right) : Infinity;
      if (gap >= -1 && gap < 60 && (!next || gap < next.gap)) next = { gap, other };
    }
    if (next && Math.abs(next.gap - CARD_GAP) > 1) add('GAP', `${next.gap.toFixed(0)}px after ${label(card)} before`, next.other);
  }

  // A closed section is one height whether or not a line stands under its title, so a list of them is even.
  for (const summary of all.filter((el) => el.matches('.ds-fold > summary'))) {
    if (Math.abs(rect(summary).height - FOLD_ROW) > 1) add('FOLD', `${rect(summary).height.toFixed(0)}px`, summary);
  }

  // On a phone a button with nothing beside it fills the line of its box.
  if (innerWidth < 900) {
    const beside = 'button, a, input, select, textarea, strong, small, p, span';
    for (const button of all.filter((el) => el.matches('.btn') && !el.closest('table, .flash, .ds-note, .li-tool, .empty-state, .ds-acc-note, .page-head, .hub-row'))) {
      const card = button.closest('.sub-pack, .edit-section, .ds-card, .settings-card, .card');
      if (!card) continue;
      const style = css(card), box = rect(button), line = Math.min(rect(card).width - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight), rect(card).width - 2 * CARD_PAD);
      const alone = ![...card.querySelectorAll(beside)].some((el) => el !== button && !button.contains(el) && !el.contains(button) && shown(el)
        && rect(el).width > 4 && rect(el).top < box.bottom - 6 && rect(el).bottom > box.top + 6);
      if (alone && box.width < line - 4) add('ALONE', `${box.width.toFixed(0)}px in a line of ${line.toFixed(0)}px`, button);
    }
  }

  // The box a choice opens («دلخواه») is the next row of its card: as far from the choices as any two rows.
  for (const group of all.filter((el) => el.matches('[data-ds-other-field]'))) {
    const field = document.querySelector(group.dataset.dsOtherField), was = field.hidden;
    field.hidden = false;
    const gap = rect(field).top - rect(group).bottom;
    field.hidden = was;
    if (Math.abs(gap - ROW_GAP) > 1) add('OPENED', `${gap.toFixed(0)}px under`, group);
  }

  // A name with no second line stands on the middle of its list row.
  for (const row of all.filter((el) => el.matches('.table-list-sm.li-tap > tbody > tr'))) {
    const name = row.querySelector(':scope > td.li-title'), second = row.querySelector(':scope > td.li-sub');
    if (!name || !shown(name) || (second && shown(second) && textBoxes(second).length)) continue;
    const words = textBoxes(name);
    if (!words.length) continue;
    const off = (Math.min(...words.map((b) => b.top)) + Math.max(...words.map((b) => b.bottom))) / 2 - (rect(row).top + rect(row).bottom) / 2;
    if (Math.abs(off) > 3) add('MIDDLE', `${off.toFixed(0)}px off the middle of its row`, name);
  }

  // Every row of a settings list says in one line what is behind it; a list of states («فروشگاه») says the state instead.
  for (const row of all.filter((el) => el.matches('.settings-hub:not(.status-hub) a.hub-row'))) {
    if (!row.closest('.settings-hub').querySelector('.hub-value') && !row.querySelector('.hub-desc')?.textContent.trim()) add('NOTE', 'no line under the name', row);
  }

  // What a window holds starts clear of the line under its title.
  const head = windowOpen && all.find((el) => el.matches('.ui-modal-head'));
  const under = head && all.filter((el) => !head.contains(el) && !el.contains(head) && el.closest('.ui-modal-panel')
    && (ownText(el) || !/^(rgba\(0, 0, 0, 0\)|transparent)$/.test(css(el).backgroundColor)) && rect(el).bottom > rect(head).bottom)
    .sort((a, b) => rect(a).top - rect(b).top)[0];
  if (under && rect(under).top - rect(head).bottom < HEAD_GAP) add('HEAD', `${(rect(under).top - rect(head).bottom).toFixed(0)}px under the title's line`, under);

  // The buttons at the bottom of a window stand on the same edges as its boxes.
  const foot = windowOpen && !windowOpen.matches('.ds-dialog') && all.find((el) => el.matches('.ds-foot-btns'));
  const body = foot && all.find((el) => el.matches('.ds-card, .fold-list') && !foot.contains(el));
  if (body) {
    const buttons = [...foot.children].filter(shown).map(rect), box = rect(body);
    const off = Math.max(Math.abs(Math.min(...buttons.map((b) => b.left)) - box.left), Math.abs(Math.max(...buttons.map((b) => b.right)) - box.right));
    if (off > 1) add('FOOT', `${off.toFixed(0)}px off the edges of the window's boxes`, foot);
  }

  // The words of a box keep 16 from its edges; only a number in the middle of its box may sit closer.
  for (const field of document.querySelectorAll('input:not([type=checkbox], [type=radio], [type=hidden], [type=file], [type=range], [type=color]), textarea')) {
    const style = css(field);
    if (!shown(field) || style.textAlign === 'center' || (style.backgroundColor === 'rgba(0, 0, 0, 0)' && style.borderTopWidth === '0px')) continue;
    const room = Math.min(parseFloat(style.paddingLeft), parseFloat(style.paddingRight));
    if (room < FIELD_PAD) add('INSET', `${room}px from the edge of its box`, field);
  }

  // Fields side by side start on one line.
  const boxOf = (field) => field.querySelector(':scope > input:not([type=hidden], [type=checkbox], [type=radio]), :scope > .ui-select, :scope > textarea, :scope > .num-stepper, :scope > .pw-field');
  const fields = all.filter((el) => el.matches('label, .form-field') && boxOf(el) && shown(boxOf(el)));
  for (const field of fields) {
    const next = field.nextElementSibling;
    if (!fields.includes(next) || Math.abs(rect(field).top - rect(next).top) > 1) continue;
    const off = rect(boxOf(field)).top - rect(boxOf(next)).top;
    if (Math.abs(off) > 1) add('PAIR', `${off.toFixed(0)}px between ${label(field)} and`, next);
  }

  // The name of a field keeps 8 above its box; the line box of the name takes up to three of them.
  for (const field of fields) {
    const box = rect(boxOf(field));
    // A name beside its box (a settings line) is not above it.
    const names = textBoxes(field).filter((line) => line.bottom <= box.top + 4 && line.left < box.right && line.right > box.left);
    if (!names.length) continue;
    const room = box.top - Math.max(...names.map((line) => line.bottom));
    if (room < FIELD_NAME_GAP) add('NAME', `${room.toFixed(0)}px above its box`, field);
  }

  // «⋯» is for two actions or more: a single one is a circle in the header itself.
  const menu = [...document.querySelectorAll(':is([data-page-more-rows], [data-page-more-danger]) .btn:not(.page-settings-row)')].filter(shown);
  if (menu.length === 1) add('MENU', 'the only action behind «⋯»:', menu[0]);

  // A button that states no colour is black here and Safari's own blue on an iPhone. A rule in a layer loses to every
  // rule of the page and wins only over the browser's own colour, so what wears it has no colour of its own.
  const UNSTATED = 'rgb(1, 2, 3)', probe = new CSSStyleSheet();
  probe.replaceSync(`@layer { button { color: ${UNSTATED}; transition: none } }`);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, probe];
  const inks = [...document.querySelectorAll('button')].filter((el) => shown(el) && css(el).color === UNSTATED);
  document.adoptedStyleSheets = document.adoptedStyleSheets.filter((sheet) => sheet !== probe);
  for (const el of inks) add('INK', 'no colour of its own', el);
  return [...found.values()];
}

/** What is drawn against what is really behind it, in the theme that is on now: words at least 4.5, the words of a control
    that is off 3, and enough of a step for a line between two rows and for the body of a control (DESIGN_SYSTEM.md §2). */
function measureContrast() {
  const pen = document.createElement('canvas').getContext('2d', { willReadFrequently: true }), memo = {};
  const rgba = (colour) => {
    if (!memo[colour]) { pen.clearRect(0, 0, 1, 1); pen.fillStyle = colour; pen.fillRect(0, 0, 1, 1); memo[colour] = [...pen.getImageData(0, 0, 1, 1).data]; }
    return memo[colour];
  };
  const light = (c) => [0.2126, 0.7152, 0.0722].reduce((sum, part, i) => { const v = c[i] / 255; return sum + part * (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); }, 0);
  const over = (top, base) => { const a = top[3] / 255; return [0, 1, 2].map((i) => top[i] * a + base[i] * (1 - a)).concat(255); };
  const behind = (el) => {
    const layers = [];
    for (let node = el; node; node = node.parentElement) {
      const layer = rgba(getComputedStyle(node).backgroundColor);
      if (layer[3]) layers.push(layer);
      if (layer[3] > 250) break;
    }
    return layers.reduceRight((base, layer) => over(layer, base), rgba('Canvas'));
  };
  const ratioOf = (a, b) => { const [low, high] = [light(a), light(b)].sort((x, y) => x - y); return (high + 0.05) / (low + 0.05); };
  // A see-through control mixes with what is behind it, and so do its words.
  const see = (el) => { let part = 1; for (let node = el; node; node = node.parentElement) part *= Number(getComputedStyle(node).opacity); return part; };
  const thin = (colour, part) => [colour[0], colour[1], colour[2], colour[3] * part];
  const named = (el) => `${el.tagName.toLowerCase()}.${String(el.className.baseVal ?? el.className).split(' ').slice(0, 3).join('.')}`;
  const dark = document.documentElement.dataset.theme === 'dark';
  const LINE_STEP = dark ? 1.2 : 1.35, BODY_STEP = dark ? 1.15 : 1.2, OFF_WORDS = 3, OFF_HUE = 60;
  // The colours were just switched: land every colour change now instead of measuring half way.
  document.getAnimations().forEach((move) => { if (move.effect && move.effect.getComputedTiming().endTime < 5000) move.finish(); });
  const open = [...document.querySelectorAll('.ui-modal.open')].pop();
  const found = new Map();
  for (const el of (open || document.body).querySelectorAll('*')) {
    if (![...el.childNodes].some((node) => node.nodeType === 3 && node.data.trim())) continue;
    if (el.closest('svg, .sr-only, [data-audit-skip]') || !el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
    const off = el.closest(':disabled, [aria-disabled="true"], .is-disabled'), part = off ? see(off) : 1;
    const ground = off ? behind(off.parentElement) : null, base = off ? over(thin(behind(el), part), ground) : behind(el);
    const own = rgba(getComputedStyle(el).color).slice(0, 3);
    if (off && off.matches('button, .btn') && Math.max(...own) - Math.min(...own) > OFF_HUE) found.set(`off ${named(el)}`, { rule: 'OFF', text: `still coloured though it is off: ${named(el)}` });
    const ink = over(thin(rgba(getComputedStyle(el).color), part), off && part < 1 ? base : behind(el)), ratio = ratioOf(ink, base);
    if (ratio >= (off ? OFF_WORDS : 4.5) - 0.05) continue;
    found.set(named(el), { rule: 'CONTRAST', text: `${ratio.toFixed(1)} ${off ? 'off ' : ''}${named(el)} «${el.textContent.trim().replace(/\s+/g, ' ').slice(0, 24)}»` });
  }
  const step = (what, el, colour, least) => {
    const base = behind(el), ratio = ratioOf(over(thin(colour, see(el)), base), base);
    if (ratio < least - 0.005) found.set(`${what} ${named(el)}`, { rule: 'FAINT', text: `${ratio.toFixed(2)} ${what} of ${named(el)}` });
  };
  const bodyStep = (el, body) => {
    // A button inside a field stands on the field, and a field drawn by its own wrapper has no body to measure.
    const field = getComputedStyle(el).position === 'absolute' && el.parentElement.querySelector(':scope > input, :scope > textarea');
    const base = behind(field && field !== el ? field : el.parentElement);
    const ratio = ratioOf(over(thin(body, see(el)), base), base);
    if (ratio < BODY_STEP - 0.005) found.set(`body ${named(el)}`, { rule: 'FAINT', text: `${ratio.toFixed(2)} body of ${named(el)} on ${named(el.parentElement)}` });
  };
  const CONTROL = 'button, .btn, input:not([type=hidden], [type=checkbox], [type=radio], [type=file], [type=range], [type=color]), textarea, .ui-switch-track, .ui-switch-chip, .ds-tag';
  // A hair of a shadow straight above or below an edge is a line: one is a separator, a second or a white one is a mistake.
  const edges = (shadow) => shadow.split(/,(?![^(]*\))/).map((one) => ({ ink: (one.match(/rgba?\([^)]*\)/) || [''])[0], at: (one.match(/-?[\d.]+px/g) || []).map(parseFloat) }))
    .filter(({ ink, at }) => ink && rgba(ink)[3] && at[0] === 0 && at[1] && Math.abs(at[1]) <= 1 && at[2] <= 1);
  for (const el of (open || document.body).querySelectorAll('*')) {
    if (el.closest('svg, .sr-only, [data-audit-skip]') || !el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
    const box = el.getBoundingClientRect();
    if (box.width < 12 || !box.height) continue;
    for (const pseudo of [null, '::before', '::after']) {
      const style = getComputedStyle(el, pseudo);
      if (pseudo && (style.content === 'none' || style.content === 'normal')) continue;
      const hairs = edges(style.boxShadow);
      if (hairs.length > 1 || hairs.some(({ ink }) => rgba(ink).slice(0, 3).every((part) => part === 255))) found.set(`double ${named(el)}`, { rule: 'DOUBLE', text: `a second line at the edge of ${named(el)}` });
      const size = pseudo ? parseFloat(style.height) : box.height, fill = rgba(style.backgroundColor);
      if (size > 0 && size <= 2 && fill[3] && parseFloat(style.width) > 40) step('line', pseudo ? el : el.parentElement, fill, LINE_STEP);
      for (const side of ['Top', 'Bottom']) {
        const line = rgba(style[`border${side}Color`]);
        if (parseFloat(style[`border${side}Width`]) > 0 && parseFloat(style[`border${side}Width`]) <= 2 && style[`border${side}Style`] !== 'none' && line[3] && !el.matches(CONTROL) && style.borderLeftWidth === '0px') step('line', el, line, LINE_STEP);
      }
    }
    const body = rgba(getComputedStyle(el).backgroundColor);
    if (el.matches(CONTROL) && body[3] && el.parentElement) bodyStep(el, body);
  }
  return [...found.values()];
}

/* The page is shown once (DESIGN_SYSTEM.md §7-1). The browser itself reports what moved between two frames; a move that
   follows a tap is the answer to it and does not count. */
function watchJumps() {
  window.auditJumps = [];
  const name = (el) => (el && el.nodeType === 1 ? `<${el.tagName.toLowerCase()}${el.id ? '#' + el.id : ''} class="${el.className.baseVal ?? el.className}">` : 'a text');
  new PerformanceObserver((list) => list.getEntries().forEach((entry) => {
    if (!entry.hadRecentInput) window.auditJumps.push({ value: entry.value, what: name(entry.sources[0] && entry.sources[0].node) });
  })).observe({ type: 'layout-shift', buffered: true });
}

function measureJumps() {
  const ALLOWED = 0.02;
  const total = window.auditJumps.reduce((sum, jump) => sum + jump.value, 0);
  if (total <= ALLOWED) return [];
  const worst = window.auditJumps.reduce((a, b) => (b.value > a.value ? b : a));
  return [{ rule: 'JUMP', text: `${worst.what} moved after the page was shown` }];
}

module.exports = { watchJumps, measureJumps, measureLayout, measureContrast };
