/* Dates and times without the browser's own picker (docs/DESIGN_SYSTEM.md): a date field opens a Persian month,
   a time field is typed as «09:30». The real <input> stays in the form with its name and its ISO value, so the
   server, the limits (min/max) and «نامحدود» work as before; without this script the browser's picker is used. */
(() => {
  'use strict';
  const MONTHS = ['فروردین', 'اردیبهشت', 'خرداد', 'تیر', 'مرداد', 'شهریور', 'مهر', 'آبان', 'آذر', 'دی', 'بهمن', 'اسفند'];
  const DAYS = ['ش', 'ی', 'د', 'س', 'چ', 'پ', 'ج'];
  const fa = (value) => String(value).replace(/\d/g, (d) => '۰۱۲۳۴۵۶۷۸۹'[d]);
  const latin = (value) => String(value).replace(/[۰-۹]/g, (d) => '۰۱۲۳۴۵۶۷۸۹'.indexOf(d)).replace(/[٠-٩]/g, (d) => '٠١٢٣٤٥٦٧٨٩'.indexOf(d));
  const div = (a, b) => Math.floor(a / b);
  const DAY = 86400000;

  /* Jalali calendar, 33-year cycle: exact for the years 1210 to 1633. */
  function toGregorian(jy, jm, jd) {
    const y = jy - 979;
    const days = 365 * y + div(y, 33) * 8 + div((y % 33 + 3), 4) + (jm < 7 ? (jm - 1) * 31 : (jm - 7) * 30 + 186) + jd - 1;
    return new Date(Date.UTC(1600, 0, 1) + (days + 79) * DAY);
  }
  const isLeap = (jy) => Math.round((toGregorian(jy + 1, 1, 1) - toGregorian(jy, 1, 1)) / DAY) === 366;
  const monthDays = (jy, jm) => (jm < 7 ? 31 : jm < 12 || isLeap(jy) ? 30 : 29);
  function toJalali(date) {
    let jy = date.getUTCFullYear() - 621;
    if (date < toGregorian(jy, 1, 1)) jy -= 1;
    let rest = Math.round((date - toGregorian(jy, 1, 1)) / DAY);
    let jm = 1;
    while (rest >= monthDays(jy, jm)) { rest -= monthDays(jy, jm); jm += 1; }
    return { jy, jm, jd: rest + 1 };
  }
  const parse = (iso) => (/^\d{4}-\d{2}-\d{2}$/.test(iso || '') ? new Date(iso + 'T00:00:00Z') : null);
  const isoOf = (date) => date.toISOString().slice(0, 10);
  function label(iso) {
    const date = parse(iso);
    if (!date) return '';
    const { jy, jm, jd } = toJalali(date);
    return `${fa(jd)} ${MONTHS[jm - 1]} ${fa(jy)}`;
  }
  const today = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Tehran' }).format(new Date());

  /* «9:5», «۰۹۳۰» and «930» are all a time; anything else is left for the form's own check to refuse. */
  function normalTime(text) {
    const raw = latin(text).replace(/[^\d:]/g, '');
    const parts = raw.includes(':') ? raw.split(':') : raw.length > 2 ? [raw.slice(0, -2), raw.slice(-2)] : [raw, '00'];
    const hour = Number(parts[0]);
    const minute = Number(parts[1] || 0);
    if (!raw || !parts[0] || hour > 23 || minute > 59) return null;
    return `${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}`;
  }

  if (typeof module === 'object' && module.exports) { module.exports = { toGregorian, toJalali, monthDays, label, isoOf, normalTime }; return; }

  let open = null;
  function close(focus) {
    if (!open) return;
    open.box.remove();
    open.button.setAttribute('aria-expanded', 'false');
    if (focus) open.button.focus();
    open = null;
  }

  function place() {
    const at = open.button.getBoundingClientRect();
    const box = open.box;
    const gap = 8;
    const width = box.offsetWidth;
    const height = box.offsetHeight;
    const below = at.bottom + gap + height <= window.innerHeight - gap;
    const left = Math.min(Math.max(gap, at.right - width), window.innerWidth - width - gap);
    box.style.setProperty('left', `${left}px`);
    box.style.setProperty('top', `${below ? at.bottom + gap : Math.max(gap, at.top - gap - height)}px`);
  }

  function pick(iso) {
    const { input } = open;
    input.value = iso;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    close(true);
  }

  function draw(focusDay) {
    const { box, input, view } = open;
    const { jy, jm } = view;
    const first = toGregorian(jy, jm, 1);
    const lead = (first.getUTCDay() + 1) % 7;
    const allowed = (iso) => (!input.min || iso >= input.min) && (!input.max || iso <= input.max);
    box.textContent = '';
    const head = document.createElement('div');
    head.className = 'date-pop-head';
    const step = (by, name, path) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'icon-btn';
      b.setAttribute('aria-label', name);
      b.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${path}"/></svg>`;
      b.addEventListener('click', () => { move(by); draw(); });
      return b;
    };
    const title = document.createElement('strong');
    title.textContent = `${MONTHS[jm - 1]} ${fa(jy)}`;
    title.setAttribute('aria-live', 'polite');
    head.append(step(-1, 'ماه قبل', 'M9 6l6 6-6 6'), title, step(1, 'ماه بعد', 'M15 6l-6 6 6 6'));
    const grid = document.createElement('div');
    grid.className = 'date-pop-grid';
    DAYS.forEach((name) => { const s = document.createElement('small'); s.textContent = name; grid.append(s); });
    for (let i = 0; i < lead; i += 1) grid.append(document.createElement('span'));
    const now = today();
    for (let jd = 1; jd <= monthDays(jy, jm); jd += 1) {
      const iso = isoOf(new Date(first.getTime() + (jd - 1) * DAY));
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = fa(jd);
      b.dataset.day = iso;
      b.disabled = !allowed(iso);
      if (iso === now) b.classList.add('is-today');
      if (iso === input.value) { b.classList.add('on'); b.setAttribute('aria-pressed', 'true'); }
      b.setAttribute('aria-label', label(iso));
      b.addEventListener('click', () => pick(iso));
      grid.append(b);
    }
    box.append(head, grid);
    place();
    const target = box.querySelector(`[data-day="${focusDay || input.value}"]:not(:disabled)`) || box.querySelector('[data-day]:not(:disabled)');
    if (target && focusDay !== undefined) target.focus();
  }

  function move(by) {
    const { view } = open;
    const index = view.jy * 12 + view.jm - 1 + by;
    open.view = { jy: div(index, 12), jm: (index % 12) + 1 };
  }

  function show(button, input) {
    if (open && open.button === button) { close(true); return; }
    close();
    const box = document.createElement('div');
    box.className = 'date-pop';
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-label', 'انتخاب تاریخ');
    (button.closest('.ui-modal') || document.body).append(box);
    const start = parse(input.value) || parse(input.min && input.min > today() ? input.min : today());
    open = { button, input, box, view: toJalali(start) };
    button.setAttribute('aria-expanded', 'true');
    draw(input.value || today());
  }

  function enhanceDate(input) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'date-field';
    button.setAttribute('aria-haspopup', 'dialog');
    button.setAttribute('aria-expanded', 'false');
    const name = input.getAttribute('aria-label');
    const text = document.createElement('span');
    button.append(text);
    button.insertAdjacentHTML('beforeend', '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4" y="5" width="16" height="15" rx="3"/><path d="M4 10h16M9 3v4M15 3v4"/></svg>');
    const sync = () => {
      text.textContent = label(input.value) || 'انتخاب تاریخ';
      button.classList.toggle('is-empty', !input.value);
      button.disabled = input.disabled;
      if (name) button.setAttribute('aria-label', `${name}: ${text.textContent}`);
    };
    /* «نامحدود» and the page's scripts set ``value`` without an event. */
    const own = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
    Object.defineProperty(input, 'value', { configurable: true, get() { return own.get.call(this); }, set(v) { own.set.call(this, v); sync(); } });
    input.classList.add('date-field-native');
    input.tabIndex = -1;
    input.after(button);
    input.addEventListener('input', sync);
    input.addEventListener('change', sync);
    input.addEventListener('focus', () => button.focus());
    new MutationObserver(sync).observe(input, { attributes: true, attributeFilter: ['disabled'] });
    if (input.form) input.form.addEventListener('reset', () => setTimeout(sync));
    button.addEventListener('click', (event) => { event.preventDefault(); show(button, input); });
    sync();
  }

  function enhanceTime(input) {
    const value = input.value;
    input.type = 'text';
    input.inputMode = 'numeric';
    input.maxLength = 5;
    input.pattern = '([01][0-9]|2[0-3]):[0-5][0-9]';
    input.title = 'ساعت و دقیقه، مثل 09:30';
    input.placeholder = input.placeholder || '09:30';
    input.autocomplete = 'off';
    input.value = value.slice(0, 5);
    input.addEventListener('change', () => { const time = normalTime(input.value); if (time) input.value = time; });
  }

  function scan(root) {
    root.querySelectorAll('input[type="date"]:not(.date-field-native)').forEach(enhanceDate);
    root.querySelectorAll('input[type="time"]').forEach(enhanceTime);
  }

  document.addEventListener('pointerdown', (event) => {
    if (open && !open.box.contains(event.target) && !open.button.contains(event.target)) close();
  }, true);
  document.addEventListener('scroll', (event) => { if (open && !open.box.contains(event.target)) close(); }, { capture: true, passive: true });
  window.addEventListener('resize', () => close());
  document.addEventListener('keydown', (event) => {
    if (!open) return;
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(true); return; }
    const jump = { ArrowRight: -1, ArrowLeft: 1, ArrowUp: -7, ArrowDown: 7 }[event.key];
    const day = jump && document.activeElement && document.activeElement.dataset && document.activeElement.dataset.day;
    if (!day) return;
    event.preventDefault();
    const next = new Date(parse(day).getTime() + jump * DAY);
    open.view = (({ jy, jm }) => ({ jy, jm }))(toJalali(next));
    draw(isoOf(next));
  }, true);

  const start = () => {
    scan(document);
    /* Windows whose body is loaded after opening (panel:modal-load, fragment-form.js). */
    new MutationObserver((changes) => {
      changes.forEach((change) => change.addedNodes.forEach((node) => { if (node.nodeType === 1 && node.querySelector) scan(node.parentElement || node); }));
    }).observe(document.body, { childList: true, subtree: true });
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
