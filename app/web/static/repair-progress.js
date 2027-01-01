/* «تعمیر نصب» on «نگهداری سرور» and the update page: after the confirm dialog the repair starts without leaving the page and a
   progress dialog follows it (check, backup, the panel's own update, restart). The panel stops answering while it
   restarts; an answer from a new boot id means the repair finished. A page opened while a repair runs shows the
   same dialog. */
(function () {
  'use strict';

  var POLL_MS = 1500;
  var WAIT_LIMIT_MS = 20 * 60 * 1000;
  var DONE_LABEL = 'تعمیر نصب تمام شد؛ پنل دوباره روشن شد';
  var RESTART_LABEL = 'پنل دوباره راه‌اندازی می‌شود…';
  var TOO_LONG = 'پنل هنوز پاسخ نداده است؛ چند دقیقهٔ دیگر صفحه را تازه کنید';
  var RESTART_PERCENT = 97;
  var progress = typeof require === 'function' ? require('./progress-bar.js') : window.PanelProgress;

  /* What the dialog shows next. ``answer`` is the status JSON or null when the panel did not answer;
     ``watch`` holds the boot id first seen, whether the update step was reached, and the last view. */
  function nextView(answer, watch) {
    var last = watch.last || { state: 'running', percent: 0, label: '' };
    if (!answer) {
      if (!watch.handedOver) return last;
      return { state: 'running', percent: Math.max(last.percent, RESTART_PERCENT), label: RESTART_LABEL };
    }
    if (watch.bootId && answer.boot_id && String(answer.boot_id) !== String(watch.bootId)) {
      return { state: 'done', percent: 100, label: DONE_LABEL };
    }
    if (answer.state === 'idle') return last;
    return {
      state: answer.state === 'done' || answer.state === 'error' ? answer.state : 'running',
      percent: Math.max(last.percent, progress.bounded(answer.percent)),
      label: String(answer.label || last.label || ''),
    };
  }

  /* The page's own address again, with only its tab and the good news. */
  function afterDone(search) {
    var tab = new URLSearchParams(search).get('tab');
    return '?' + new URLSearchParams(tab ? { tab: tab, ok: DONE_LABEL } : { ok: DONE_LABEL }).toString();
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { nextView: nextView, afterDone: afterDone };
    return;
  }

  var modal = document.getElementById('modal-repair');
  if (!modal) return;
  var statusUrl = modal.getAttribute('data-repair-status');
  var actionPath = modal.getAttribute('data-repair-action');
  var hero = modal.querySelector('[data-repair-hero]');
  var noteEl = modal.querySelector('[data-repair-note]');
  var watch = null;
  var timer = 0;

  function render(view) {
    progress.showCard(hero, {
      percent: view.percent, label: view.label, tone: view.state === 'done' ? 'ok' : (view.state === 'error' ? 'err' : ''),
    });
    noteEl.hidden = view.state !== 'running';
  }

  function readStatus() {
    return fetch(statusUrl, { credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } })
      .then(function (res) { return res.ok ? res.json() : null; })
      .catch(function () { return null; });
  }

  function finish(view) {
    if (view.state !== 'done') return;
    window.setTimeout(function () {
      var url = new URL(window.location.href);
      url.search = afterDone(url.search);
      window.location.replace(url.toString());
    }, POLL_MS);
  }

  function tick() {
    var current = watch;
    readStatus().then(function (answer) {
      if (current !== watch || current.stopped) return;
      if (answer && !watch.bootId) watch.bootId = answer.boot_id || '';
      if (answer && answer.phase === 'update') watch.handedOver = true;
      var view = nextView(answer, watch);
      if (view.state === 'running' && Date.now() - watch.started > WAIT_LIMIT_MS) {
        view = { state: 'error', percent: view.percent, label: TOO_LONG };
      }
      watch.last = view;
      render(view);
      if (view.state === 'running') timer = window.setTimeout(tick, POLL_MS);
      else finish(view);
    });
  }

  /* Opens the dialog on ``firstView``; polling starts with tick(), once the repair is known to have started. */
  function show(firstView) {
    window.clearTimeout(timer);
    watch = { bootId: '', handedOver: false, last: firstView, started: Date.now(), stopped: false };
    render(firstView);
    if (typeof window.openModal === 'function') window.openModal(modal);
  }

  function fail(message) {
    window.clearTimeout(timer);
    if (watch) watch.stopped = true;
    render({ state: 'error', percent: watch ? watch.last.percent : 0, label: message });
  }

  function csrfToken(form) {
    var field = form.querySelector('input[name="csrf_token"]');
    if (field && field.value) return field.value;
    var match = document.cookie.match(/(?:^|; )csrf=([^;]*)/);
    return match ? decodeURIComponent(match[1]) : '';
  }

  function startRepair(form, phrase) {
    var token = csrfToken(form);
    var body = new URLSearchParams();
    body.append('csrf_token', token);
    body.append('confirm_phrase', phrase);
    show({ state: 'running', percent: 0, label: 'شروع تعمیر نصب…' });
    fetch(form.action, {
      method: 'POST', credentials: 'same-origin', body: body,
      headers: { Accept: 'application/json', 'X-CSRF-Token': token },
    })
      .then(function (res) { return res.json().catch(function () { return null; }); })
      .then(function (answer) {
        if (answer && answer.ok) tick();
        else fail((answer && answer.message) || 'تعمیر نصب شروع نشد؛ صفحه را تازه کنید');
      })
      .catch(function () { fail('ارتباط با پنل برقرار نشد؛ صفحه را تازه کنید'); });
  }

  function confirmOptions(form) {
    return {
      title: form.getAttribute('data-confirm-title') || 'تعمیر نصب',
      message: form.getAttribute('data-confirm') || '',
      warn: form.hasAttribute('data-confirm-warn'),
      confirmPhrase: form.getAttribute('data-confirm-phrase') || '',
      phraseLabel: form.getAttribute('data-confirm-phrase-label') || '',
      confirmLabel: form.getAttribute('data-confirm-label') || 'تأیید',
    };
  }

  /* Capture on window runs before the shared confirm handler on document, which would leave the page. */
  window.addEventListener('submit', function (event) {
    var form = event.target;
    if (!(form instanceof HTMLFormElement) || form.getAttribute('action') !== actionPath) return;
    if (typeof window.panelConfirm !== 'function') return;
    event.preventDefault();
    event.stopImmediatePropagation();
    window.panelConfirm(confirmOptions(form)).then(function (result) {
      if (result && result.ok) startRepair(form, String(result.phrase || ''));
    });
  }, true);

  readStatus().then(function (answer) {
    if (answer && answer.state === 'running') {
      show({ state: 'running', percent: progress.bounded(answer.percent), label: String(answer.label || '') });
      tick();
    }
  });
})();
