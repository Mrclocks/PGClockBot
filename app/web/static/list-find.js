/* Search and «روشن / خاموش» over a list that is whole on the page (macro list_find). Rows are the table rows of the
   target; a heading row (.plan-cat-head) leaves with its last visible row. */
(function (root) {
  'use strict';

  function fold(text) {
    return String(text || '')
      .replace(/[\u06f0-\u06f9]/g, function (d) { return String(d.charCodeAt(0) - 0x06f0); })
      .replace(/\u064a/g, '\u06cc').replace(/\u0643/g, '\u06a9').replace(/\u200c/g, ' ')
      .toLowerCase().trim();
  }

  function matches(row, query, state) {
    if (state && row.state !== state) return false;
    return !query || fold(row.text).indexOf(fold(query)) >= 0;
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { fold: fold, matches: matches };
    return;
  }

  function wire(bar) {
    var doc = bar.ownerDocument;
    var target = doc.getElementById(bar.getAttribute('data-list-find'));
    if (!target) return;
    var input = bar.querySelector('input');
    var label = bar.querySelector('[data-find-label]');
    var state = '';

    function apply() {
      var head = null;
      var shown = 0;
      function closeHead() { if (head) head.hidden = !shown && Boolean(input.value || state); }
      target.querySelectorAll('tbody > tr, .list-row, .todo-row, .item-row').forEach(function (row) {
        if (row.classList.contains('plan-cat-head')) { closeHead(); head = row; shown = 0; return; }
        if (row.classList.contains('plan-cat-add')) { closeHead(); head = null; row.hidden = Boolean(input.value || state); return; }
        var title = row.querySelector('.li-title, [data-find-text]');
        var sub = row.querySelector('.li-sub, .todo-copy small, .item-copy small');
        var on = matches({ text: title ? title.textContent + (sub ? sub.textContent : '') : row.textContent, state: row.getAttribute('data-state') || '' }, input.value, state);
        row.hidden = !on;
        if (on) shown += 1;
      });
      closeHead();
    }

    input.addEventListener('input', apply);
    bar.querySelectorAll('[data-find-state]').forEach(function (choice, _i, all) {
      choice.addEventListener('click', function () {
        state = choice.getAttribute('data-find-state');
        all.forEach(function (one) { one.toggleAttribute('aria-current', one === choice); });
        label.textContent = choice.textContent.trim();
        label.closest('.filter-menu').classList.toggle('is-on', Boolean(state));
        apply();
      });
    });
    bar.hidden = false;
  }

  root.document.querySelectorAll('[data-list-find]').forEach(wire);
})(typeof window !== 'undefined' ? window : globalThis);
