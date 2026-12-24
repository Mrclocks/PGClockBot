/* One touch on a row opens it (DESIGN_SYSTEM.md §5). A row that is a page, a conversation or a person is a link or
   opens that card already; every other row opens the item card (_item_card.html), built from the row itself: its
   columns by their names, then what can be done to it. The row's own buttons and forms are moved into the card and
   put back, never copied, so their listeners, ids and permission checks stay single. */
(function (root) {
  'use strict';

  var CARD_ID = 'modal-item-card';
  var MAX_BUTTONS = 2;
  var NUMBER_LABEL = 'شماره';
  var EMPTY = ['', '—', '-', '–'];

  /** «۱۱۶ سفارش» or «۷ از ۵۳ کاربر» names one thing: «سفارش», «کاربر». */
  function nounOf(countText) {
    return String(countText || '').replace(/[\d۰-۹٬,.]+/g, ' ').replace(/(^|\s)از(?=\s)/g, ' ').replace(/\s+/g, ' ').trim();
  }

  /** Two buttons at most, the other harmless actions as rows, and what hurts last. */
  function arrange(actions) {
    var safe = actions.filter(function (action) { return !action.isDanger; });
    return {
      buttons: safe.slice(0, MAX_BUTTONS),
      rows: safe.slice(MAX_BUTTONS),
      danger: actions.filter(function (action) { return action.isDanger; }),
    };
  }

  function isEmptyText(text) {
    return EMPTY.indexOf(String(text || '').replace(/\s+/g, ' ').trim()) >= 0;
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { nounOf: nounOf, arrange: arrange, isEmptyText: isEmptyText };
    return;
  }

  var doc = root.document;
  var CHEVRON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m15 6-6 6 6 6"/></svg>';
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
    return [table.id || '', box ? box.value : form ? form.getAttribute('action') : row.id || index].join(':');
  }

  function prepareRow(table, row, index) {
    var title = row.querySelector('td.li-title');
    if (!title || row.querySelector('td[colspan]') || row.hasAttribute('data-row-plain')) return;
    var name = nameElement(title);
    var value = row.querySelector('td.li-value');
    if (value && isEmptyText(value.textContent)) value.classList.add('is-empty');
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

  function factOf(cell, head) {
    var label = head ? head.textContent.trim() : '';
    if (label === '#') label = NUMBER_LABEL;
    if (!label || cell.matches('.li-title, .col-select, .col-actions, .li-more, .li-go')) return null;
    var copy = cell.cloneNode(true);
    var hasOwnText = copy.querySelector('.li-hide') || copy.matches('.li-sub');
    if (hasOwnText) copy.querySelectorAll('.li-only').forEach(function (el) { el.remove(); });
    copy.querySelectorAll('.person-tag').forEach(function (el) { el.remove(); });
    if (isEmptyText(copy.textContent)) return null;
    copy.querySelectorAll('[id]').forEach(function (el) { el.removeAttribute('id'); });
    var row = make('div', 'card-row');
    row.appendChild(make('span', 'card-row-name', label));
    var value = make('span', 'card-row-value');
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

  function headOf(row, control) {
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

  function fill(row, control) {
    giveBack();
    var table = row.closest('table');
    var heads = table.tHead ? table.tHead.rows[0].cells : [];
    var body = doc.getElementById('item-card-body');
    var parts = arrange(menuItems(row).map(borrow));
    doc.getElementById('item-card-title').textContent = nounOf((table.querySelector('.li-count') || {}).textContent) || 'جزئیات';
    body.replaceChildren(headOf(row, control));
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
    if (facts.length) body.appendChild(group(facts, 'card-rows'));
    row.querySelectorAll('[data-card-list]').forEach(function (source) { body.appendChild(listOf(source)); });
    if (parts.rows.length) body.appendChild(group(parts.rows.map(function (action) { return action.el; }), 'card-rows page-more-rows'));
    if (parts.danger.length) body.appendChild(group(parts.danger.map(function (action) { return action.el; }), 'card-rows page-more-rows'));
  }

  doc.addEventListener('click', function (event) {
    var control = event.target.closest ? event.target.closest('[data-row-card]') : null;
    if (!control) return;
    event.preventDefault();
    // A button made again after a save (window-place.js) stands outside the table: its row is found by its key.
    var key = control.getAttribute('data-row-card');
    var own = control.closest('tr') ? control : Array.prototype.find.call(doc.querySelectorAll('tr [data-row-card]'), function (el) {
      return el.getAttribute('data-row-card') === key;
    });
    if (!own) return;
    fill(own.closest('tr'), own);
    root.openModal(CARD_ID, { from: own });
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
