/* Daily bars like «فروش امروز» on «خانه», no library. Text lives in HTML so it never stretches.
   The same chart draws any daily count (orders, new users) when the card names its metric. */
(function (root) {
  'use strict';

  // Shared figure formatting (fa-number.js): a page global in the browser, a module in Node tests.
  var numbers = root.PanelNumbers || (typeof require === "function" ? require("./fa-number.js") : null);

  function fa(value) {
    return numbers.faNumber(value);
  }

  function fullToman(value) {
    return numbers.formatInt(value);
  }

  function trimNumber(value, digits) {
    var fixed = Number(value).toFixed(digits);
    return fixed.indexOf('.') === -1 ? fixed : fixed.replace(/0+$/, '').replace(/\.$/, '');
  }

  // Short Toman amount: «4.82 میلیون» / «250 هزار» / «1.5 هزار» / «900».
  function compactToman(value) {
    var n = Math.abs(Number(value) || 0);
    if (n >= 1e9) return fa(trimNumber(n / 1e9, 2)) + ' میلیارد';
    if (n >= 1e6) return fa(trimNumber(n / 1e6, 2)) + ' میلیون';
    if (n >= 1e3) return fa(trimNumber(n / 1e3, 1)) + ' هزار';
    return fa(Math.round(n));
  }

  var SCALE_STEPS = 4;
  // Four equal steps on round numbers that cover the peak with a little headroom, so the curve
  // uses most of the plot height.
  function niceScale(peak) {
    var target = Math.max(peak, 1) * 1.1 / SCALE_STEPS;
    var power = Math.pow(10, Math.floor(Math.log10(target)));
    var steps = [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10];
    var step = power * 10;
    for (var i = 0; i < steps.length; i++) {
      if (steps[i] * power >= target) { step = steps[i] * power; break; }
    }
    return { step: step, max: step * SCALE_STEPS };
  }

  // Counts are whole numbers: the same scale with a whole step of at least one.
  function niceCountScale(peak) {
    var step = Math.max(1, Math.ceil(niceScale(peak).step));
    return { step: step, max: step * SCALE_STEPS };
  }

  var BYTE_UNITS = [[Math.pow(1024, 4), 'ترابایت'], [Math.pow(1024, 3), 'گیگابایت'], [Math.pow(1024, 2), 'مگابایت'], [1024, 'کیلوبایت']];
  function byteUnit(value) {
    for (var i = 0; i < BYTE_UNITS.length; i++) if (value >= BYTE_UNITS[i][0]) return BYTE_UNITS[i];
    return [1, 'بایت'];
  }

  // Traffic in the largest unit that keeps it at one or more: «12.5 گیگابایت».
  function formatBytes(value) {
    var n = Math.max(0, Number(value) || 0), unit = byteUnit(n);
    return fa(trimNumber(n / unit[0], unit[0] === 1 ? 0 : 2)) + ' ' + unit[1];
  }

  // Round steps in the unit of the peak, so the ticks read 2, 4, 6 rather than 2.15, 4.29.
  function niceByteScale(peak) {
    var unit = byteUnit(peak)[0], scale = niceScale(peak / unit);
    return { step: scale.step * unit, max: scale.max * unit };
  }

  // Centre of day ``index`` measured from the plot's left edge: the oldest day stands at the right and
  // today at the left, as Persian text reads. Bars, labels and pointer all use this one measure.
  function dayX(index, count, width) {
    return width - (width * (index + 0.5)) / count;
  }

  /** Width of a bar: at most the 22 of the bars on «خانه», and air between thirty of them. */
  function barWidth(count, width) {
    return Math.min(22, (width / count) * 0.62);
  }

  /** A bar with a round top from ``base`` up to ``top``; a day without anything is a low round mark, not a gap. */
  function barPath(x, top, base, size) {
    var r = size / 2, shoulder = Math.min(top + r, base);
    return 'M' + (x - r) + ',' + base + ' V' + shoulder + ' A' + r + ',' + r + ' 0 0 1 ' + (x + r) + ',' + shoulder + ' V' + base + ' Z';
  }

  var api = {
    fa: fa, fullToman: fullToman, compactToman: compactToman, niceScale: niceScale, niceCountScale: niceCountScale,
    formatBytes: formatBytes, niceByteScale: niceByteScale, dayX: dayX, barWidth: barWidth, barPath: barPath,
  };
  if (typeof module !== 'undefined' && module.exports) { module.exports = api; return; }
  if (!root.document) return;

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var PAD = 14;
  var HOURS = 24;
  // A range is known by its number of bars: a week, a month, or the hours of a day.
  var RANGES = {
    7: { name: '۷ روز', before: 'نسبت به هفتهٔ قبل' },
    24: { name: '۲۴ ساعت', before: 'نسبت به ۲۴ ساعت قبل' },
    30: { name: '۳۰ روز', before: 'نسبت به ماه قبل' },
  };
  var dayFormat = null;
  // The Owner's chosen calendar (Jalali by default) and Persian month names and digits.
  var dayLocale = (numbers && numbers.dateLocale ? numbers.dateLocale() : 'fa-IR-u-ca-persian') + '-nu-arabext';
  try { dayFormat = new Intl.DateTimeFormat(dayLocale, { day: 'numeric', month: 'short' }); } catch (e) { dayFormat = null; }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function dayLabel(day, days) {
    if (days <= HOURS) return day.weekday;
    return dayFormat ? dayFormat.format(new Date(day.date + 'T12:00:00')) : day.date;
  }

  function Chart(card) {
    this.card = card;
    this.plot = card.querySelector('[data-plot]');
    this.total = card.querySelector('[data-total]');
    this.delta = card.querySelector('[data-delta]');
    this.empty = card.querySelector('[data-empty]');
    this.endpoint = card.getAttribute('data-endpoint');
    // Revenue in Toman unless the card names another daily figure, counted in its noun.
    this.metric = card.getAttribute('data-metric') || 'revenue';
    this.isCount = card.getAttribute('data-unit') === 'count';
    this.isBytes = card.getAttribute('data-unit') === 'bytes';
    // The second figure of a day in bytes instead of a count: what the money of that day paid for.
    this.isExtraBytes = card.getAttribute('data-extra-unit') === 'bytes';
    this.noun = card.getAttribute('data-noun') || '';
    this.extraKey = card.getAttribute('data-extra');
    this.extraNoun = card.getAttribute('data-extra-noun') || '';
    this.title = card.getAttribute('data-title') || 'نمودار فروش';
    this.prevNone = card.getAttribute('data-prev-none') || 'دورهٔ قبل فروشی نداشت';
    this.cache = {};
    this.days = 7;
    this.active = null;
    var self = this;
    ['data-trend', 'data-trend-24', 'data-trend-30'].forEach(function (name) {
      var initial = null;
      try { initial = JSON.parse(card.getAttribute(name) || 'null'); } catch (e) { initial = null; }
      if (initial && initial.days) self.cache[initial.days.length] = initial;
    });
    this.bind();
    var asked = Number(card.getAttribute('data-initial-days'));
    var first = RANGES[asked] ? asked : 7;
    if (this.cache[first]) this.show(first); else this.load(first);
  }

  Chart.prototype.amount = function (value) {
    if (this.isBytes) return formatBytes(value);
    return fullToman(value) + ' ' + (this.isCount ? this.noun : 'تومان');
  };

  Chart.prototype.tickText = function (value) {
    if (this.isBytes) return formatBytes(value);
    return this.isCount ? fullToman(value) : compactToman(value);
  };

  Chart.prototype.bind = function () {
    var self = this;
    var buttons = this.card.querySelectorAll('[data-range]');
    Array.prototype.forEach.call(buttons, function (button) {
      button.addEventListener('click', function () { self.show(Number(button.getAttribute('data-range'))); });
    });
    var redraw = function () { self.draw(); };
    if (root.ResizeObserver) new root.ResizeObserver(redraw).observe(this.plot); else root.addEventListener('resize', redraw);
    this.plot.addEventListener('pointermove', function (event) { self.pick(event); });
    this.plot.addEventListener('pointerdown', function (event) { self.pick(event); });
    this.plot.addEventListener('pointerleave', function () { self.setActive(null); });
    this.plot.addEventListener('keydown', function (event) { self.key(event); });
    this.plot.addEventListener('blur', function () { self.setActive(null); });
  };

  Chart.prototype.show = function (days) {
    this.days = days;
    Array.prototype.forEach.call(this.card.querySelectorAll('[data-range]'), function (button) {
      var on = Number(button.getAttribute('data-range')) === days;
      button.classList.toggle('on', on);
      button.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    if (this.cache[days]) { this.render(); return; }
    this.load(days);
  };

  Chart.prototype.load = function (days) {
    var self = this;
    if (!this.endpoint) { this.card.classList.add('is-error'); return; }
    this.card.classList.add('is-loading');
    root.fetch(this.endpoint + '?days=' + days, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
      .then(function (response) { if (!response.ok) throw new Error('trend'); return response.json(); })
      .then(function (data) { self.cache[days] = data; if (self.days === days) self.render(); })
      .catch(function () { self.card.classList.add('is-error'); })
      .then(function () { self.card.classList.remove('is-loading'); });
  };

  Chart.prototype.render = function () {
    this.card.classList.remove('is-error');
    var data = this.cache[this.days];
    if (!data) return;
    if (this.total) this.total.textContent = this.amount(data.total);
    if (this.delta) {
      var pct = data.change_pct;
      var label = RANGES[this.days].before;
      this.delta.className = 'sales-delta' + (pct == null || pct === 0 ? ' flat' : pct > 0 ? ' up' : ' down');
      this.delta.textContent = pct == null ? this.prevNone : (pct === 0 ? 'بدون تغییر ' : (pct > 0 ? '▲ ' : '▼ ')) + (pct === 0 ? '' : fa(Math.abs(pct)) + '٪ ') + label;
    }
    this.card.classList.toggle('is-empty', !data.has_data);
    if (this.empty) this.empty.hidden = !!data.has_data;
    this.plot.setAttribute('aria-label', this.title + ' ' + RANGES[this.days].name + ' اخیر؛ جمع ' + this.amount(data.total));
    this.active = null;
    this.draw();
  };

  Chart.prototype.geometry = function (data, width, height) {
    var peak = 0, metric = this.metric;
    data.days.forEach(function (d) { peak = Math.max(peak, d[metric]); });
    var scale = this.isBytes ? niceByteScale(peak) : this.isCount ? niceCountScale(peak) : niceScale(peak);
    var count = data.days.length;
    var xs = function (i) { return dayX(i, count, width); };
    var ys = function (v) { return height - PAD - (v / scale.max) * (height - PAD * 2); };
    return { scale: scale, x: xs, y: ys, count: count };
  };

  Chart.prototype.draw = function () {
    var data = this.cache[this.days];
    if (!data || !data.has_data) { this.plot.textContent = ''; return; }
    var width = this.plot.clientWidth, height = this.plot.clientHeight;
    if (!width || !height) return;
    var g = this.geometry(data, width, height);
    this.g = g;
    this.plot.textContent = '';
    var i;
    for (i = 0; i <= SCALE_STEPS; i++) {
      var value = g.scale.step * i, top = g.y(value) + 'px';
      var line = el('div', 'sc-grid'); line.style.top = top; this.plot.appendChild(line);
      var tick = el('span', 'sc-ytick', value ? this.tickText(value) : '۰'); tick.style.top = top; this.plot.appendChild(tick);
    }
    var metric = this.metric;
    var svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('class', 'sc-svg');
    svg.setAttribute('width', width); svg.setAttribute('height', height);
    svg.setAttribute('aria-hidden', 'true');
    var size = barWidth(g.count, width);
    this.bars = data.days.map(function (d, index) {
      var bar = document.createElementNS(SVG_NS, 'path');
      bar.setAttribute('class', 'sc-bar');
      bar.setAttribute('d', barPath(g.x(index), g.y(d[metric]), g.y(0), size));
      svg.appendChild(bar);
      return bar;
    });
    this.plot.appendChild(svg);
    var week = this.days <= 7, narrow = width < 520, hourly = this.days === HOURS, days = this.days;
    var every = hourly ? (narrow ? 8 : 4) : narrow ? 14 : 5;
    data.days.forEach(function (d, index) {
      var last = index === data.days.length - 1, first = index === 0;
      if (!week && !first && !last && (index % every !== 0 || index >= data.days.length - 3)) return;
      // Seven whole names do not fit a phone: their first letters, as on «خانه».
      var text = week && narrow ? d.weekday.charAt(0) : last ? (hourly ? 'الان' : 'امروز') : dayLabel(d, days);
      var atEdge = !week && (first || last);
      var label = el('span', 'sc-xtick' + (atEdge ? (last ? ' is-end' : ' is-start') : ''), text);
      if (!atEdge) label.style.left = g.x(index) + 'px';
      this.plot.appendChild(label);
    }, this);
    this.tip = el('div', 'sc-tip'); this.tip.hidden = true; this.tip.setAttribute('role', 'status'); this.plot.appendChild(this.tip);
    this.setActive(this.active);
  };

  Chart.prototype.setActive = function (index) {
    this.active = index;
    if (!this.bars) return;
    var data = this.cache[this.days];
    var shown = index == null ? this.bars.length - 1 : index;
    this.bars.forEach(function (bar, at) { bar.classList.toggle('is-shown', at === shown); });
    this.tip.hidden = index == null;
    if (index == null) return;
    var day = data.days[index];
    this.tip.textContent = '';
    var when = dayLabel(day, this.days);
    var detail = this.isBytes ? '' : this.isExtraBytes ? ' · ' + formatBytes(day[this.extraKey]) : this.isCount
      ? (this.extraKey ? ' · ' + fa(day[this.extraKey]) + ' ' + this.extraNoun : '')
      : this.extraKey ? '' : ' · ' + fa(day.orders) + ' سفارش';
    this.tip.appendChild(el('span', null, when + detail));
    this.tip.appendChild(el('b', null, this.amount(day[this.metric])));
    var tipWidth = this.tip.offsetWidth, width = this.plot.clientWidth;
    this.tip.style.left = Math.min(Math.max(this.g.x(index), tipWidth / 2), width - tipWidth / 2) + 'px';
  };

  Chart.prototype.pick = function (event) {
    var data = this.cache[this.days];
    if (!data || !data.has_data || !this.g) return;
    var rect = this.plot.getBoundingClientRect();
    var fromLeft = event.clientX - rect.left;
    var best = 0, bestDistance = Infinity;
    for (var i = 0; i < this.g.count; i++) {
      var distance = Math.abs(this.g.x(i) - fromLeft);
      if (distance < bestDistance) { bestDistance = distance; best = i; }
    }
    this.setActive(best);
  };

  Chart.prototype.key = function (event) {
    var data = this.cache[this.days];
    if (!data || !data.has_data) return;
    var last = data.days.length - 1;
    var current = this.active == null ? last : this.active;
    // Right-to-left: the right arrow goes back in time.
    if (event.key === 'ArrowRight') current = Math.max(0, current - 1);
    else if (event.key === 'ArrowLeft') current = Math.min(last, current + 1);
    else if (event.key === 'Home') current = 0;
    else if (event.key === 'End') current = last;
    else return;
    event.preventDefault();
    this.setActive(current);
  };

  function init() {
    Array.prototype.forEach.call(document.querySelectorAll('[data-sales-chart]'), function (card) {
      if (card.__salesChart) return;
      card.__salesChart = new Chart(card);
    });
  }
  document.addEventListener('DOMContentLoaded', init);
  document.addEventListener('panel-widgets-ready', init);
  document.addEventListener('panel:dom-ready', init);
  if (document.readyState !== 'loading') init();
})(typeof window !== 'undefined' ? window : globalThis);
