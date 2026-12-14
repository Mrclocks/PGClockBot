/* After a panel restart («راه‌اندازی مجدد پنل», «ذخیره و راه‌اندازی مجدد»): show where the restart is, then reload.
   The page carries the boot id it was restarted from (data-restart-wait); /health/detail reports the current one.
   While the old process still answers the panel is stopping; while nothing answers it is starting; a new boot id
   means it is back. The bar moves inside each stage's range with time, so it never stands still or runs ahead of
   what the panel reports. The page's forms are inert until it reloads, so nothing is sent to a stopping panel. Gives up after
   WAIT_LIMIT_MS. */
(function () {
  'use strict';

  var WAIT_LIMIT_MS = 120000;
  var POLL_MS = 1500;
  var DONE_PAUSE_MS = 600;
  // Each stage fills its own part of the bar over about STAGE_FILL_MS; «back» is always 100.
  var STAGE_FILL_MS = 20000;
  var STAGES = {
    stopping: { from: 5, to: 35, label: 'در حال توقف پنل…' },
    starting: { from: 35, to: 90, label: 'در حال روشن شدن پنل…' },
    back: { from: 100, to: 100, label: 'پنل دوباره روشن شد' },
  };

  function restartFinished(health, preBoot) {
    return Boolean(health && health.boot_id && preBoot && String(health.boot_id) !== String(preBoot));
  }

  // null answer = the panel is down between the two processes.
  function stageOf(health, preBoot) {
    if (restartFinished(health, preBoot)) return 'back';
    return health ? 'stopping' : 'starting';
  }

  // A later stage never moves the bar back; time spent in a stage moves it towards the stage's end.
  function percentFor(stage, msInStage, previous) {
    var range = STAGES[stage];
    var share = Math.min(Math.max(msInStage, 0) / STAGE_FILL_MS, 1);
    var value = Math.round(range.from + (range.to - range.from) * share);
    return Math.max(value, previous || 0);
  }

  function faDigits(value) {
    return String(value).replace(/\d/g, function (d) { return '۰۱۲۳۴۵۶۷۸۹'[Number(d)]; });
  }

  function nextUrl(href, finished) {
    var url = new URL(href);
    url.searchParams.delete('restarting');
    url.searchParams.set(finished ? 'ok' : 'err',
      finished ? 'پنل دوباره روشن شد' : 'پنل هنوز پاسخ نداده است؛ چند لحظهٔ دیگر صفحه را تازه کنید');
    return url.toString();
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { restartFinished: restartFinished, stageOf: stageOf, percentFor: percentFor, nextUrl: nextUrl, STAGES: STAGES };
    return;
  }

  var note = document.querySelector('[data-restart-wait]');
  if (!note) return;
  var preBoot = note.getAttribute('data-restart-wait');
  var bar = note.querySelector('[role="progressbar"]');
  var fill = note.querySelector('[data-restart-fill]');
  var stageText = note.querySelector('[data-restart-stage]');
  var percentText = note.querySelector('[data-restart-percent]');
  var started = Date.now();
  var stage = 'stopping';
  var stageStarted = started;
  var shown = 0;

  (note.closest('.ds') || document).querySelectorAll('form').forEach(function (form) { form.inert = true; });

  function show(nextStage) {
    if (nextStage !== stage) {
      stage = nextStage;
      stageStarted = Date.now();
    }
    shown = percentFor(stage, Date.now() - stageStarted, shown);
    if (fill) fill.style.setProperty('--p', String(shown));
    if (bar) bar.setAttribute('aria-valuenow', String(shown));
    if (stageText) stageText.textContent = STAGES[stage].label;
    if (percentText) percentText.textContent = faDigits(shown) + '٪';
  }

  function readHealth() {
    return fetch('/health/detail', { credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } })
      .then(function (res) { return res.ok ? res.json() : null; })
      .catch(function () { return null; });
  }

  function tick() {
    readHealth().then(function (health) {
      var next = stageOf(health, preBoot);
      // Once the old process has stopped answering, a late answer from it does not count as «stopping» again.
      show(next === 'stopping' && stage !== 'stopping' ? stage : next);
      if (next === 'back') {
        window.setTimeout(function () { window.location.replace(nextUrl(window.location.href, true)); }, DONE_PAUSE_MS);
      } else if (Date.now() - started > WAIT_LIMIT_MS) {
        window.location.replace(nextUrl(window.location.href, false));
      } else {
        window.setTimeout(tick, POLL_MS);
      }
    });
  }

  show('stopping');
  window.setTimeout(tick, POLL_MS);
})();
