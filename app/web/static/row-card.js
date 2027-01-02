/* One touch on a row opens it (DESIGN_SYSTEM.md §5). A row that is a page, a conversation or a person is a link or
   opens that card already; every other row opens the item card (_item_card.html), built from the row itself: its
   columns by their names, then what can be done to it. The row's own buttons and forms are moved into the card and
   put back, never copied, so their listeners, ids and permission checks stay single. */
(function (root) {
  'use strict';

  var CARD_ID = 'modal-item-card';
  var MAX_BUTTONS = 2;
  var NUMBER_LABEL = 'شماره';
  var STATE_LABEL = 'وضعیت';
  var EMPTY = ['', '—', '-', '–'];

  /** «۱۱۶ سفارش» or «۷ از ۵۳ کاربر» names one thing: «سفارش», «کاربر». */
  function nounOf(countText) {
    return String(countText || '').replace(/[\d۰-۹٬,.]+/g, ' ').replace(/(^|\s)از(?=\s)/g, ' ').replace(/\s+/g, ' ').trim();
  }

  /** Two buttons at most at the top; the rest stand together at the end, what hurts after the others. */
  function arrange(actions) {
    var safe = actions.filter(function (action) { return !action.isDanger; });
    return {
      buttons: safe.slice(0, MAX_BUTTONS),
      rest: safe.slice(MAX_BUTTONS).concat(actions.filter(function (action) { return action.isDanger; })),
    };
  }

  function isEmptyText(text) {
    return EMPTY.indexOf(String(text || '').replace(/\s+/g, ' ').trim()) >= 0;
  }

  /** Yes and no belong together under the thing they decide; the rest keeps its place. */
  function split(actions) {
    var yes = actions.filter(function (action) { return !action.isDanger; }).slice(0, 1);
    return { decide: yes.concat(actions.filter(function (action) { return action.isDanger; })), rest: actions.filter(function (action) {
      return !action.isDanger && action !== yes[0];
    }) };
  }

  /** The row to open once ``key`` was answered: the one that stood after it, or one that slid in from the next page. */
  function nextOf(key, before, now) {
    var after = before.slice(before.indexOf(key) + 1).find(function (one) { return now.indexOf(one) >= 0; });
    return after || now.find(function (one) { return before.indexOf(one) < 0; }) || null;
  }

  /** What a column is called in the card. The list's own header cell (count, «انتخاب») stands over the state. */
  function labelOf(text, isListHead) {
    if (isListHead) return STATE_LABEL;
    var label = text.trim();
    return label === '#' ? NUMBER_LABEL : label;
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { nounOf: nounOf, arrange: arrange, isEmptyText: isEmptyText, split: split, nextOf: nextOf, labelOf: labelOf };
    return;
  }

  var doc = root.document;
  var CHEVRON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m15 6-6 6 6 6"/></svg>';
  var NEXT_KEY = 'panel-card-rows';
  var LONG_TEXT = 40;
  var DELETE = /^\s*حذف/;
  var borrowed = [];
  var customers = new WeakMap();

  function make(tag, className, text) {
    var el = doc.createElement(tag);
    if (className) el.className = className;
    if (text) el.textContent = text;
    return el;
  }

  /* ---- The row: its name is the one control, a chevron says that it leads on ---- */
  function menuItems(row) {
    var cell = row.querySelector('td.col-actions');
    if (!cell) return [];
    var menu = cell.querySelector('.row-actions-menu');
    return Array.prototype.filter.call((menu || cell).children, function (el) {
      return !el.matches('.row-actions, .muted, .li-open') && el.matches('form, a, button, details, div, label');
    });
  }

  function nameElement(cell) {
    var named = cell.querySelector('.cell-name-link, .cell-user-link, .cell-name-text, a[href], .plan-name-cell');
    if (named) return named;
    var first = Array.prototype.find.call(cell.children, function (el) {
      return !el.matches('.badge, .person-tag, .li-id, .li-only, small, .li-hide');
    });
    if (first) return first;
    var span = make('span', 'cell-name-text');
    var texts = Array.prototype.filter.call(cell.childNodes, function (node) { return node.nodeType === 3 && node.textContent.trim(); });
    cell.prepend(span);
    texts.forEach(function (node) { span.appendChild(node); });
    return span;
  }

  function become(el, tag, attributes) {
    var control = make(tag, 'cell-name-text cell-name-link');
    Object.keys(attributes).forEach(function (name) { control.setAttribute(name, attributes[name]); });
    control.setAttribute('dir', 'auto');
    while (el.firstChild) control.appendChild(el.firstChild);
    el.replaceWith(control);
    return control;
  }

  function keyOf(table, row, index) {
    var box = row.querySelector('.table-select-input');
    var form = row.querySelector('td.col-actions form[action]');
    return [table.id || '', box ? box.value : form ? form.getAttribute('action') : row.id || '#' + index].join(':');
  }

  /** The text of a cell in a row; what only the card shows (.li-hide) is left out. */
  function shownText(cell) {
    var copy = cell.cloneNode(true);
    copy.querySelectorAll('.li-hide').forEach(function (el) { el.remove(); });
    return copy.textContent;
  }

  function prepareRow(table, row, index) {
    var title = row.querySelector('td.li-title');
    if (!title || row.querySelector('td[colspan]') || row.hasAttribute('data-row-plain')) return;
    var name = nameElement(title);
    var value = row.querySelector('td.li-value');
    if (value && isEmptyText(shownText(value))) value.classList.add('is-empty');
    var box = row.querySelector('.table-select-input');
    if (box) box.setAttribute('aria-label', 'انتخاب ' + name.textContent.trim());
    var page = row.querySelector('td.col-actions a.li-open[href]') || (name.matches('a[href]') ? name : null);
    var items = menuItems(row);
    if (page) {
      if (page === name) name.classList.add('cell-name-text', 'cell-name-link');
      else become(name, 'a', { href: page.getAttribute('href') });
    } else if (name.matches('[data-modal-open="modal-user-card"]') && !table.hasAttribute('data-item-list')) {
      name.classList.add('cell-name-text', 'cell-name-link');
    } else if (items.length || table.hasAttribute('data-item-list') || row.querySelector('td.li-wide')) {
      if (name.matches('[data-modal-open="modal-user-card"]')) customers.set(row, name.cloneNode(true));
      become(name, 'button', { type: 'button', 'data-row-card': keyOf(table, row, index) });
    } else return;
    if (row.querySelector('td.li-go')) return;
    var go = make('td', 'li-go');
    go.setAttribute('aria-hidden', 'true');
    go.innerHTML = CHEVRON;
    row.appendChild(go);
  }

  /* ---- The card ---- */
  function giveBack() {
    borrowed.splice(0).forEach(function (loan) {
      loan.el.className = loan.className;
      loan.button.className = loan.buttonClass;
      (loan.extra || []).forEach(function (el) { el.remove(); });
      loan.home.appendChild(loan.el);
    });
  }

  function borrow(el) {
    var button = el.matches('form, div') ? el.querySelector('button, a') || el : el;
    var isAskedTwice = el.matches('[data-confirm-warn], [data-confirm-danger]');
    borrowed.push({ el: el, button: button, home: el.parentNode, className: el.className, buttonClass: button.className });
    button.classList.remove('btn-sm');
    return { el: el, button: button, isDanger: isAskedTwice || button.matches('.btn-danger') };
  }

  /** The parts of a second line stand apart in the row by its own dot (panel-rows.css); the card writes that dot. */
  function separate(copy) {
    Array.prototype.filter.call(copy.children, function (part) { return !isEmptyText(part.textContent); }).forEach(function (part, index) {
      var before = part.previousSibling;
      var hasOwnLine = part.matches('.text-block');
      if (index && !hasOwnLine && !(before && before.nodeType === 3 && before.textContent.trim())) part.before(' · ');
    });
  }

  function factOf(cell, head) {
    var label = head ? labelOf(head.textContent, head.matches('.li-head')) : '';
    if (!label || cell.matches('.li-title, .col-select, .col-actions, .li-more, .li-go, [data-in-hero]')) return null;
    var copy = cell.cloneNode(true);
    var hasOwnText = copy.querySelector('.li-hide') || copy.matches('.li-sub');
    if (hasOwnText) copy.querySelectorAll('.li-only').forEach(function (el) { el.remove(); });
    copy.querySelectorAll('.person-tag, [data-in-hero]').forEach(function (el) { el.remove(); });
    if (isEmptyText(copy.textContent)) return null;
    if (copy.matches('.li-sub')) separate(copy);
    return lineOf(label, copy);
  }

  /** One fact: its name, and its value at the other side or, when it is a sentence, under it. */
  function lineOf(label, source) {
    var copy = source.cloneNode(true);
    copy.querySelectorAll('[id]').forEach(function (el) { el.removeAttribute('id'); });
    var isLong = copy.textContent.trim().length > LONG_TEXT;
    var row = make('div', isLong ? 'card-row is-long' : 'card-row');
    row.appendChild(make('span', 'card-row-name', label));
    var value = make('span', 'card-row-value');
    if (copy.classList.contains('text-pre-wrap')) value.classList.add('text-pre-wrap');
    if (copy.hasAttribute('dir')) value.setAttribute('dir', copy.getAttribute('dir'));
    copy.querySelectorAll('button, a').forEach(function (el) { el.replaceWith.apply(el, el.childNodes); });
    while (copy.firstChild) value.appendChild(copy.firstChild);
    value.querySelectorAll('.li-hide, .li-only').forEach(function (el) { el.classList.remove('li-hide', 'li-only'); });
    row.appendChild(value);
    return row;
  }

  function group(rows, className) {
    var box = make('section', 'card-group');
    var list = make('div', className);
    rows.forEach(function (row) { list.appendChild(row); });
    box.appendChild(list);
    return box;
  }

  /** What can be done, last in the card: two capsules in a row at most, «حذف» in a row of its own. */
  function capsules(actions) {
    var box = make('div', 'card-actions');
    actions.forEach(function (action) {
      if (!action.isDanger) action.button.classList.add('btn-ghost');
      action.button.classList.remove('btn-ok');
      if (DELETE.test(action.button.textContent)) action.button.setAttribute('data-apart', '');
      box.appendChild(action.el);
    });
    return box;
  }

  /** People or parts the row keeps for its card: a title and one line for each. */
  function listOf(source) {
    var rows = Array.prototype.map.call(source.children, function (child) {
      var row = make('div', 'card-row');
      var name = make('span', 'card-row-name is-subject');
      var title = child.querySelector('.li-title');
      var sub = child.querySelector('.li-sub');
      name.appendChild(make('span', '', title ? title.textContent.trim() : ''));
      if (sub) name.appendChild(make('small', '', Array.prototype.map.call(sub.querySelectorAll('.badge'), function (tag) {
        return tag.textContent.trim();
      }).join(' · ') || sub.textContent.replace(/\s+/g, ' ').trim()));
      row.appendChild(name);
      var value = child.querySelector('.li-value');
      if (value) row.appendChild(make('span', 'card-row-value', value.textContent.trim()));
      return row;
    });
    var box = group(rows, 'card-rows');
    box.prepend(make('h4', 'card-group-title', source.getAttribute('data-card-list')));
    return box;
  }

  /** What only the card says, written in the row as a hidden list of names and values. */
  function factsOf(source) {
    return Array.prototype.map.call(source.children, function (pair) {
      return lineOf(pair.querySelector('dt').textContent.trim(), pair.querySelector('dd'));
    });
  }

  /** The receipt as the customer sent it, first in the card: a touch enlarges it, a text stands as a text. */
  function photoOf(action) {
    var button = action.button;
    var box = make('div', 'card-photo');
    var text = button.getAttribute('data-receipt-text');
    if (text) box.appendChild(make('p', 'receipt-text', text));
    if (button.getAttribute('data-receipt-count') === '0') return box;
    button.className = 'card-photo-open';
    var photo = make('img');
    photo.alt = 'رسید پرداخت';
    photo.src = button.getAttribute('data-receipt-open') + '?n=0';
    photo.addEventListener('error', function () { box.classList.add('is-missing'); });
    var lost = make('b', 'card-photo-lost', 'عکس رسید نیامد؛ دوباره باز کنید');
    button.prepend(photo, lost);
    borrowed[borrowed.length - 1].extra = [photo, lost];
    box.appendChild(button);
    var count = Number(button.getAttribute('data-receipt-count') || 1);
    if (count > 1) box.appendChild(make('p', 'card-photo-count', root.PanelNumbers.faDigits(count) + ' عکس دارد؛ برای دیدن همه بزنید'));
    return box;
  }

  function customerRow(row) {
    var link = customers.get(row);
    if (!link) return null;
    var button = make('button', 'card-row');
    Array.prototype.forEach.call(link.attributes, function (attribute) {
      if (/^data-(?!card-context)/.test(attribute.name)) button.setAttribute(attribute.name, attribute.value);
    });
    button.type = 'button';
    button.appendChild(make('span', 'card-row-name', 'مشتری'));
    button.setAttribute('aria-label', 'مشتری ' + link.textContent.trim());
    var end = make('span', 'li-go');
    end.innerHTML = CHEVRON;
    button.appendChild(end);
    return button;
  }

  /** The name without the warnings that stand beside it in the row. */
  function titleOf(control) {
    var copy = control.cloneNode(true);
    copy.querySelectorAll('.badge, .li-only').forEach(function (el) { el.remove(); });
    return copy.textContent.replace(/\s+/g, ' ').trim();
  }

  /** The name of the row, or what the row keeps for its card instead of it: a ticket, a result with its bar. */
  function headOf(row, control) {
    var hero = row.querySelector('template[data-card-hero]');
    if (hero) return hero.content.cloneNode(true);
    var head = make('header', 'person-head');
    head.appendChild(make('h3', 'person-name', titleOf(control)));
    head.lastChild.setAttribute('dir', 'auto');
    var tags = row.querySelectorAll('td.li-title .person-tag');
    if (tags.length) {
      var line = make('p', 'person-tags');
      tags.forEach(function (tag) { line.appendChild(tag.cloneNode(true)); });
      head.appendChild(line);
    }
    return head;
  }

  /** The rows of the list by key; of one that decides, only those that still wait for an answer. */
  function rowKeys(table) {
    return Array.prototype.filter.call(table.querySelectorAll('tbody [data-row-card]'), function (el) {
      return !table.hasAttribute('data-card-decide') || el.closest('tr').querySelector('.row-actions');
    }).map(function (el) { return el.getAttribute('data-row-card'); });
  }

  /** «رسید ۳ از ۱۴»: where the open row stands among the ones that wait. */
  function placeOf(table, control, noun) {
    var at = rowKeys(table).indexOf(control.getAttribute('data-row-card')) + 1;
    var index = at && at + Number(table.getAttribute('data-card-offset') || 0);
    var total = Number(table.getAttribute('data-card-total') || rowKeys(table).length);
    return total > 1 && index > 0 ? noun + ' ' + root.PanelNumbers.faDigits(index) + ' از ' + root.PanelNumbers.faDigits(total) : noun;
  }

  function decideFoot(actions) {
    var foot = make('div', 'ui-modal-sticky-save ds-foot');
    var buttons = make('div', 'ds-foot-btns');
    actions.forEach(function (action) { buttons.appendChild(action.el); });
    foot.appendChild(buttons);
    return foot;
  }

  /** The answers stand at the foot of the window, under the part that scrolls (as a form's «ذخیره» does). */
  function showFoot(foot) {
    var panel = doc.querySelector('#' + CARD_ID + ' .ui-modal-panel');
    var old = panel.querySelector(':scope > .ds-foot');
    if (old) old.remove();
    if (foot) panel.appendChild(foot);
    panel.style.setProperty('--modal-save-footer-h', (foot ? Math.ceil(foot.getBoundingClientRect().height) : 0) + 'px');
  }

  function fill(row, control) {
    giveBack();
    var table = row.closest('table');
    var heads = table.tHead ? table.tHead.rows[0].cells : [];
    var body = doc.getElementById('item-card-body');
    var noun = nounOf((table.querySelector('.li-count') || {}).textContent) || 'جزئیات';
    var isDecided = table.hasAttribute('data-card-decide');
    var photo = null;
    var actions = menuItems(row).filter(function (el) {
      if (!el.matches('[data-receipt-open]')) return true;
      photo = photoOf(borrow(el));
      return false;
    }).map(borrow);
    var decision = isDecided ? split(actions) : { decide: [], rest: actions };
    var parts = isDecided ? { buttons: [], rest: decision.rest } : arrange(actions);
    doc.getElementById('item-card-title').textContent = isDecided ? placeOf(table, control, noun) : noun;
    body.replaceChildren(headOf(row, control));
    var lead = row.querySelector('template[data-card-lead]');
    if (lead) body.appendChild(lead.content.cloneNode(true));
    if (photo) body.appendChild(photo);
    if (parts.buttons.length) {
      var buttons = make('div', 'card-buttons');
      parts.buttons.forEach(function (action, index) {
        action.button.classList.remove('btn-ok');
        action.button.classList.toggle('btn-ghost', index > 0);
        buttons.appendChild(action.el);
      });
      body.appendChild(buttons);
    }
    var facts = Array.prototype.map.call(row.cells, function (cell) { return factOf(cell, heads[cell.cellIndex]); }).filter(Boolean);
    var customer = customerRow(row);
    if (customer) facts.unshift(customer);
    row.querySelectorAll('[data-card-facts]').forEach(function (source) { facts = facts.concat(factsOf(source)); });
    if (facts.length) body.appendChild(group(facts, 'card-rows'));
    row.querySelectorAll('[data-card-list]').forEach(function (source) { body.appendChild(listOf(source)); });
    if (parts.rest.length) body.appendChild(capsules(parts.rest));
    if (isDecided) keepRows(table);
    return decision.decide.length ? decideFoot(decision.decide) : null;
  }

  function keepRows(table) {
    try { root.sessionStorage.setItem(NEXT_KEY, JSON.stringify(rowKeys(table))); } catch (error) { /* switched off: the next row is opened by hand */ }
  }

  /** The answered row left the list: its card goes on with the next one that waits. */
  function rowAfter(key) {
    var table = doc.querySelector('table[data-card-decide]');
    if (!table) return null;
    var before = [];
    try { before = JSON.parse(root.sessionStorage.getItem(NEXT_KEY) || '[]'); } catch (error) { return null; }
    return before.indexOf(key) < 0 ? null : findRow(nextOf(key, before, rowKeys(table)));
  }

  function findRow(key) {
    return Array.prototype.find.call(doc.querySelectorAll('tr [data-row-card]'), function (el) {
      return el.getAttribute('data-row-card') === key;
    });
  }

  doc.addEventListener('click', function (event) {
    var control = event.target.closest ? event.target.closest('[data-row-card]') : null;
    if (!control) return;
    event.preventDefault();
    // A button made again after a save (window-place.js) stands outside the table: its row is found by its key.
    var key = control.getAttribute('data-row-card');
    var own = control.closest('tr') ? control : findRow(key) || rowAfter(key);
    if (!own) return;
    var foot = fill(own.closest('tr'), own);
    root.openModal(CARD_ID, { from: own });
    showFoot(foot);
  });

  /* A new row (a filter answered by the server, a board drawn again) is prepared like the others. */
  function prepare(table) {
    Array.prototype.forEach.call(table.tBodies, function (body) {
      Array.prototype.forEach.call(body.rows, function (row, index) { prepareRow(table, row, index); });
    });
  }

  doc.querySelectorAll('table.li-tap').forEach(prepare);
  root.panelRowCard = { prepare: prepare, nounOf: nounOf };
})(typeof window !== 'undefined' ? window : globalThis);
