/* «کمپین جدید»: how many people the chosen group and range hold, read again whenever one of them changes.
   The figure is only information; the server fixes the recipients when the draft is made. */
(function (root) {
  'use strict';

  /** The address that answers with the count of one choice, or '' while the range is not a number the server takes. */
  function countUrl(audience, days) {
    var range = Number(days);
    if (!audience || !Number.isInteger(range) || range < 1 || range > 365) return '';
    return '/campaigns?audience=' + encodeURIComponent(audience) + '&days=' + range;
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { countUrl: countUrl };
    return;
  }
  var form = root.document.getElementById('campaign-form');
  var out = form && form.querySelector('[data-campaign-count]');
  if (!out) return;
  var asked = 0;
  form.addEventListener('change', function (event) {
    if (event.target.name !== 'audience' && event.target.name !== 'days') return;
    var url = countUrl(form.elements.audience.value, form.elements.days.value);
    if (!url) return;
    var turn = ++asked;
    out.textContent = '…';
    root.fetch(url, { credentials: 'same-origin' }).then(function (response) {
      return response.ok ? response.text() : '';
    }).then(function (html) {
      if (turn !== asked) return;
      var fresh = html && new root.DOMParser().parseFromString(html, 'text/html').querySelector('[data-campaign-count]');
      out.textContent = fresh ? fresh.textContent : '؟';
    }).catch(function () { if (turn === asked) out.textContent = '؟'; });
  });
})(typeof window !== 'undefined' ? window : globalThis);
