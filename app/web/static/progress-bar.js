/* Moves the bar of a running job (DESIGN_SYSTEM.md §6-4): its percent, the stage it is in and the state it ended with. The figure beside it
   counts up to the percent the server told and never passes it, so a jump from 35 to 55 is not seen as one. */
(function (root) {
  'use strict';

  var COUNT_MS = 900;
  var STATE_WORDS = { '': 'در حال انجام', ok: 'تمام شد', warn: 'منتظر', err: 'متوقف شد' };

  function bounded(value) {
    var n = Number(value);
    if (typeof value === 'boolean' || !isFinite(n)) return 0;
    return Math.max(0, Math.min(100, Math.round(n)));
  }

  /** "done", "now", "next" or "stop" of the stage at ``index`` while the job is in stage ``at``. */
  function stageState(index, at, tone) {
    if (tone === 'ok' || index < at) return 'done';
    if (index > at) return 'next';
    return tone === 'err' ? 'stop' : 'now';
  }

  /** The stage a percent falls in; ``starts`` holds where each stage begins. */
  function stageAt(percent, starts) {
    var at = 0;
    starts.forEach(function (start, index) { if (percent >= start) at = index; });
    return at;
  }

  /** What the figure shows ``elapsed`` ms after it left ``from`` for ``to``. */
  function countedTo(from, to, elapsed) {
    var left = 1 - Math.min(1, Math.max(0, elapsed) / COUNT_MS);
    return left ? from + Math.floor((to - from) * (1 - left * left * left)) : to;
  }

  function isStill() {
    return root.document.hidden || (root.matchMedia && root.matchMedia('(prefers-reduced-motion: reduce)').matches);
  }

  function write(el, value) { el.textContent = root.PanelNumbers.faDigits(value) + '٪'; }

  function count(el, to) {
    var from = Number(el.dataset.shown || 0);
    if (Number(el.dataset.target) === to) return;
    el.dataset.target = String(to);
    if (to <= from || isStill()) { el.dataset.shown = String(to); write(el, to); return; }
    var started = null;
    root.requestAnimationFrame(function step(now) {
      if (Number(el.dataset.target) !== to) return;
      if (started === null) started = now;
      var value = countedTo(from, to, now - started);
      el.dataset.shown = String(value);
      write(el, value);
      if (value < to) root.requestAnimationFrame(step);
    });
  }

  /** Marks the stages of a bar, or of the list under it. */
  function mark(box, at, tone) {
    box.querySelectorAll('[data-state]').forEach(function (el, index) { el.dataset.state = stageState(index, at, tone); });
  }

  /** ``view``: {percent, at?, tone?, number?}; without ``at`` the stage follows from the percent. */
  function show(bar, view) {
    if (!bar) return;
    var percent = bounded(view.percent), tone = view.tone || '';
    bar.style.setProperty('--p', String(percent));
    bar.setAttribute('aria-valuenow', String(percent));
    bar.dataset.tone = tone;
    bar.classList.toggle('is-live', !tone);
    if (bar.classList.contains('is-steps')) {
      var starts = Array.prototype.map.call(bar.children, function (el) { return Number(el.style.getPropertyValue('--from')); });
      mark(bar, view.at === undefined ? stageAt(percent, starts) : view.at, tone);
    }
    if (view.number) count(view.number, percent);
  }

  /** A job drawn with run_card(): the bar, its figure, the state in a word and the step in a sentence. */
  function showCard(card, view) {
    if (!card) return;
    var tone = view.tone || '';
    card.dataset.tone = tone;
    card.querySelector('[data-run-state]').textContent = STATE_WORDS[tone] || STATE_WORDS[''];
    if (view.label !== undefined) card.querySelector('[data-run-label]').textContent = view.label;
    show(card.querySelector('[role="progressbar"]'), {
      percent: view.percent, at: view.at, tone: tone, number: card.querySelector('[data-run-percent]'),
    });
  }

  /** Where the page was drawn, for a script that takes over a job which already runs: {percent, at}. */
  function read(bar) {
    return { percent: bounded(bar && bar.getAttribute('aria-valuenow')), at: bar ? bar.querySelectorAll('[data-state="done"]').length : 0 };
  }

  var api = { bounded: bounded, stageState: stageState, stageAt: stageAt, countedTo: countedTo, mark: mark, read: read, show: show, showCard: showCard, COUNT_MS: COUNT_MS };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.PanelProgress = api;
})(typeof window !== 'undefined' ? window : globalThis);
