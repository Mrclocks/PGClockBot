/* List layout for tables marked .table-list-sm (styles in panel.css).
   - «N سرویس» buttons open the row's nested list (aria-expanded / aria-controls).
   - The header sort menu offers only the columns a template marks with
     data-list-sort-label (one direction each, data-list-sort-dir) and drives the table's
     own header sort (panel.js), so the desktop and the list stay in the same order. A
     column the server sorts (data-sort-href) shows as chosen when its aria-sort is set.
   - A modal body marked [data-load-fragment] is filled from the opener's data-modal-load. */
(function () {
  'use strict';

  /* A menu with fewer choices than this is no choice at all: it is not shown. */
  var MIN_SORT_OPTIONS = 2;

  /* [{listLabel, listDir, listOrder, sortType, active}] in header order (null for a column
     that is not offered) → menu options {value: "index:direction", label, active}, by
     listOrder and then header order, so every list reads «جدیدترین» first and «نام» last. */
  function sortOptions(headers) {
    var picked = [];
    headers.forEach(function (h, index) {
      if (!h || !h.sortType || !h.listLabel) return;
      var order = Number(h.listOrder);
      picked.push({
        order: Number.isFinite(order) ? order : Infinity,
        index: index,
        value: index + ':' + (h.listDir === 'descending' ? 'descending' : 'ascending'),
        label: h.listLabel,
        active: h.active === true,
      });
    });
    if (picked.length < MIN_SORT_OPTIONS) return [];
    picked.sort(function (a, b) { return a.order - b.order || a.index - b.index; });
    return picked.map(function (p) { return { value: p.value, label: p.label, active: p.active }; });
  }

  function parseSortValue(value) {
    var parts = String(value || '').split(':');
    var index = Number(parts[0]);
    if (parts.length !== 2 || !Number.isInteger(index) || index < 0) return null;
    if (parts[1] !== 'ascending' && parts[1] !== 'descending') return null;
    return { index: index, direction: parts[1] };
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { sortOptions: sortOptions, parseSortValue: parseSortValue };
  }
  if (typeof document === 'undefined') return;

  function headerCells(table) {
    var row = table.tHead && table.tHead.rows[0];
    return row ? Array.prototype.slice.call(row.cells) : [];
  }

  /* A list whose template marks no order still offers its sortable columns once it is long enough to need one. */
  var MIN_ROWS_FOR_SORT = 6;
  function ownSortSelect(table, heads) {
    var home = table.querySelector('th.li-head');
    if (!home || !table.tBodies[0] || table.tBodies[0].rows.length < MIN_ROWS_FOR_SORT) return null;
    if (table.querySelector('.plan-cat-head')) return null;
    heads.forEach(function (th) {
      var type = th.getAttribute('data-sort-type');
      var name = th.textContent.trim();
      if (!type || !name || th === home) return;
      th.setAttribute('data-list-sort-label', name);
      th.setAttribute('data-list-sort-dir', type === 'text' ? 'ascending' : 'descending');
    });
    var select = document.createElement('select');
    select.className = 'select-sm li-sort';
    select.setAttribute('data-list-sort', '');
    select.setAttribute('aria-label', 'مرتب‌سازی');
    select.hidden = true;
    home.appendChild(select);
    return select;
  }

  function buildSortMenu(table) {
    var heads = headerCells(table);
    var select = table.querySelector('[data-list-sort]') || ownSortSelect(table, heads);
    if (!select) return;
    /* The control is a round button; its menu is as wide as its choices need. */
    select.parentElement.setAttribute('data-menu-min-width', '176');
    var options = sortOptions(heads.map(function (th) {
      return {
        listLabel: (th.getAttribute('data-list-sort-label') || '').trim(),
        listDir: th.getAttribute('data-list-sort-dir'),
        listOrder: th.getAttribute('data-list-sort-order'),
        sortType: th.getAttribute('data-sort-type'),
        active: th.hasAttribute('data-sort-href') && th.hasAttribute('aria-sort'),
      };
    }));
    if (!options.length) {
      /* Nothing worth choosing: drop the menu so no empty control is left in the header. */
      var enhanced = select.closest('.ui-select');
      (enhanced || select).remove();
      return;
    }
    /* An empty, disabled first option keeps «مرتب‌سازی» as the closed label (panel.js reads
       the placeholder attribute) without listing it as a choice in the open menu. */
    var placeholder = document.createElement('option');
    placeholder.value = '';
    placeholder.disabled = true;
    placeholder.selected = true;
    select.appendChild(placeholder);
    select.setAttribute('placeholder', 'مرتب‌سازی');
    options.forEach(function (o) {
      var opt = document.createElement('option');
      opt.value = o.value;
      opt.textContent = o.label;
      if (o.active) {
        placeholder.selected = false;
        opt.selected = true;
      }
      select.appendChild(opt);
    });
    select.hidden = false;
    select.addEventListener('change', function () {
      var pick = parseSortValue(select.value);
      var th = pick && heads[pick.index];
      if (!th) return;
      /* panel.js flips the current direction on click: set the opposite first. */
      th.setAttribute('aria-sort', pick.direction === 'ascending' ? 'descending' : 'ascending');
      th.click();
    });
  }

  /* The cells a wide screen adds to a row (.li-wide, up to MAX_WIDE): numbered, and named after their column. */
  var MAX_WIDE = 3;
  function markWide(table) {
    var heads = headerCells(table);
    var most = 0;
    Array.prototype.forEach.call(table.tBodies, function (body) {
      Array.prototype.forEach.call(body.rows, function (row) {
        var n = 0;
        Array.prototype.forEach.call(row.cells, function (cell) {
          if (!cell.classList.contains('li-wide') || n >= MAX_WIDE) return;
          n += 1;
          var head = heads[cell.cellIndex];
          var text = cell.textContent.trim();
          cell.classList.add('li-x' + n);
          cell.classList.toggle('is-empty', !text || text === '—');
          cell.setAttribute('data-label', head ? head.textContent.trim() : '');
        });
        most = Math.max(most, n);
      });
    });
    if (most) table.classList.add('li-cols-' + most);
  }

  /* After a fragment lands, panel:fragment-loaded tells page scripts which button opened it (ok is false on failure). */
  var LOAD_LIMIT_MS = 20000;
  var loads = new WeakMap();
  var ON_ITS_WAY = '<p class="sr-only">در حال بارگذاری…</p><div class="wait-lines" aria-hidden="true">' +
    '<span class="wait"></span><span class="wait wait--long"></span>'.repeat(4) + '</div>';

  /* The window opens as tall as this kind of card was last time, so its answer does not move it. */
  function lastHeightKey(target) { return 'panel-window-height:' + target.id; }
  function readLastHeight(target) {
    try { return Number(window.sessionStorage.getItem(lastHeightKey(target))) || 0; } catch (error) { return 0; }
  }
  function keepHeight(target) {
    try { window.sessionStorage.setItem(lastHeightKey(target), String(target.offsetHeight)); } catch (error) { /* storage is off: the usual height is used */ }
  }
  async function loadFragment(url, target, button) {
    // Only the last load of a window may fill it: a slow first answer must not cover the second.
    var turn = (loads.get(target) || 0) + 1;
    loads.set(target, turn);
    target.setAttribute('data-loading', '');
    var limit = new AbortController();
    var timer = setTimeout(function () { limit.abort(); }, LOAD_LIMIT_MS);
    var height = readLastHeight(target);
    target.style.minHeight = height ? height + 'px' : '';
    target.innerHTML = ON_ITS_WAY;
    var ok = false;
    try {
      var resp = await fetch(url, { credentials: 'same-origin', headers: { Accept: 'text/html' }, signal: limit.signal });
      var html = await resp.text();
      if (loads.get(target) !== turn) return;
      ok = resp.ok;
      target.innerHTML = resp.ok || resp.status === 403 || resp.status === 404
        ? html
        : '<div class="flash err">بارگذاری ناموفق بود.</div>';
    } catch (e) {
      if (loads.get(target) !== turn) return;
      target.innerHTML = '<div class="flash err">بارگذاری ناموفق بود.</div>';
    } finally {
      clearTimeout(timer);
    }
    target.removeAttribute('data-loading');
    target.style.minHeight = '';
    if (ok) keepHeight(target);
    target.dispatchEvent(new CustomEvent('panel:fragment-loaded', { bubbles: true, detail: { ok: ok, button: button || null } }));
  }

  /* The user card's photo fades in over the initial; a missing one (404) leaves the initial.
     load/error do not bubble, so listen in the capture phase. */
  document.addEventListener('load', function (e) {
    if (e.target instanceof Element && e.target.matches('img[data-user-photo]')) e.target.classList.add('is-loaded');
  }, true);
  document.addEventListener('error', function (e) {
    if (e.target instanceof Element && e.target.matches('img[data-user-photo]')) e.target.remove();
  }, true);

  document.addEventListener('panel:modal-load', function (ev) {
    var d = ev.detail || {};
    var target = d.target && document.getElementById(d.target);
    if (!target || !target.hasAttribute('data-load-fragment') || !d.url) return;
    loadFragment(d.url, target, d.button);
  });

  /* .has-more on a second line that runs past its edge and is not scrolled to the end. */
  function markOverflow(cells) {
    // Every width is read before the first class is written, so a long list is laid out once.
    var more = cells.map(function (cell) { return cell.scrollWidth - cell.clientWidth - Math.abs(cell.scrollLeft) > 1; });
    cells.forEach(function (cell, i) { cell.classList.toggle('has-more', more[i]); });
  }

  function watchOverflow(table) {
    var cells = Array.from(table.querySelectorAll('td.li-sub'));
    if (!cells.length) return;
    markOverflow(cells);
    cells.forEach(function (cell) {
      cell.addEventListener('scroll', function () { markOverflow([cell]); }, { passive: true });
    });
    if (typeof ResizeObserver !== 'undefined') {
      var ro = new ResizeObserver(function () { markOverflow(cells); });
      ro.observe(table);
    }
  }

  document.querySelectorAll('table.table-list-sm').forEach(function (table) {
    markWide(table);
    buildSortMenu(table);
    watchOverflow(table);
  });
})();
