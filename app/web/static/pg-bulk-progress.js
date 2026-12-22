/* Follows the bulk change of panel users on «عملیات گروهی کاربران» and shows its result once it ended. */
(function () {
  'use strict';

  var POLL_MS = 3000;
  var FA_DIGITS = '۰۱۲۳۴۵۶۷۸۹';

  function faNumber(value) {
    var grouped = String(Math.max(0, Math.round(Number(value) || 0))).replace(/\B(?=(\d{3})+$)/g, '٬');
    return grouped.replace(/[0-9]/g, function (d) { return FA_DIGITS[Number(d)]; });
  }

  /* What to draw for a status answer; null keeps the page as it is (the panel did not answer). */
  function viewOf(answer) {
    if (!answer || typeof answer.open !== 'boolean') return null;
    if (!answer.open) return { ended: true };
    var percent = Math.max(0, Math.min(100, Math.round(Number(answer.percent) || 0)));
    return {
      ended: false, percent: percent, percentText: faNumber(percent) + '٪', label: String(answer.label || ''),
      tone: answer.waiting ? 'warn' : '', handled: faNumber(answer.handled), total: faNumber(answer.total),
    };
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { viewOf: viewOf, faNumber: faNumber };
    return;
  }

  var card = document.querySelector('[data-bulk-status]');
  if (!card) return;
  var fill = card.querySelector('[data-bulk-fill]');

  function text(name, value) {
    card.querySelector('[data-bulk-' + name + ']').textContent = value;
  }

  function draw(view) {
    fill.style.setProperty('--p', String(view.percent));
    card.querySelector('[role="progressbar"]').setAttribute('aria-valuenow', String(view.percent));
    card.querySelector('[data-bulk-hero]').setAttribute('data-tone', view.tone);
    text('label', view.label);
    text('percent', view.percentText);
    text('handled', view.handled);
    text('total', view.total);
  }

  function tick() {
    if (document.hidden) { window.setTimeout(tick, POLL_MS); return; }
    fetch(card.getAttribute('data-bulk-status'), {
      credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' },
    })
      .then(function (res) { return res.ok ? res.json() : null; })
      .catch(function () { return null; })
      .then(function (answer) {
        var view = viewOf(answer);
        if (view && view.ended) { window.location.replace(window.location.pathname); return; }
        if (view) draw(view);
        window.setTimeout(tick, POLL_MS);
      });
  }

  fill.style.setProperty('--p', fill.getAttribute('data-percent') || '0');
  window.setTimeout(tick, POLL_MS);
})();
