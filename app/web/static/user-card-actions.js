/* The user card: its own actions return to the list it was opened over (``return_to``), and
   a card opened from a table row that still has a «⋯» menu carries that row's actions (approve, reject, …).
   The row's own forms and buttons are copied, so every action keeps its route, permission check and
   confirmation; actions the card already has (edit, message, the card itself) are not repeated.
   A row without other actions leaves the card with its default buttons. */
(function () {
  'use strict';
  var CARD_OWN_MODALS = ['modal-user-card', 'modal-user-message', 'modal-user-edit', 'modal-reseller-edit'];
  var DEFAULT_TITLE = 'اقدام‌های این ردیف';
  var ACTION_SELECTOR = 'form, button, a[href]';

  function sectionTitle(context) {
    var label = String(context || '').trim();
    return label ? 'اقدام‌های ' + label : DEFAULT_TITLE;
  }

  function opensCardOwnModal(el) {
    var openers = [el].concat(Array.prototype.slice.call(el.querySelectorAll('[data-modal-open]')));
    return openers.some(function (node) {
      return CARD_OWN_MODALS.indexOf(node.getAttribute('data-modal-open')) !== -1;
    });
  }

  function isRowAction(el) {
    return el.matches(ACTION_SELECTOR) && !opensCardOwnModal(el);
  }

  // Where a form of the card posts to: the card and the row may both offer the same thing.
  function formTarget(el) {
    var form = el.matches('form') ? el : null;
    return form ? form.getAttribute('action') : null;
  }

  function rowActions(opener, body) {
    var row = opener && opener.closest('tr');
    var menu = row && row.querySelector('.row-actions-menu');
    if (!menu) return [];
    var own = Array.prototype.map.call(body.querySelectorAll('form'), formTarget);
    var ownLabels = Array.prototype.map.call(body.querySelectorAll('form button'), labelOf);
    return Array.prototype.filter.call(menu.children, function (el) {
      return isRowAction(el) && own.indexOf(formTarget(el)) === -1 && ownLabels.indexOf(labelOf(el)) === -1;
    });
  }

  // The list's own address with its filter, order and page, without what a past answer left on it.
  function returnAddress(href) {
    var url = new URL(href);
    ['ok', 'err', '_', 'edit', 'uid'].forEach(function (key) { url.searchParams.delete(key); });
    return url.pathname + url.search;
  }

  function setReturn(form) {
    var input = form.querySelector('input[name="return_to"]');
    if (!input) {
      input = document.createElement('input');
      input.type = 'hidden';
      input.name = 'return_to';
      form.appendChild(input);
    }
    input.value = returnAddress(window.location.href);
  }

  function labelOf(el) {
    return el.textContent.replace(/\s+/g, ' ').trim();
  }

  // A copy without ids (they stay unique on the page) and at the card's button size.
  function copyAction(el) {
    var copy = el.cloneNode(true);
    [copy].concat(Array.prototype.slice.call(copy.querySelectorAll('[id], .btn-sm'))).forEach(function (node) {
      node.removeAttribute('id');
      node.classList.remove('btn-sm');
    });
    return copy;
  }

  function buildSection(doc, title, actions) {
    var section = doc.createElement('section');
    section.className = 'card-group user-card-row-actions';
    var heading = doc.createElement('h4');
    heading.className = 'card-group-title';
    heading.textContent = title;
    var grid = doc.createElement('div');
    grid.className = 'card-rows page-more-rows';
    actions.forEach(function (el) { grid.appendChild(copyAction(el)); });
    section.appendChild(heading);
    section.appendChild(grid);
    return section;
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { sectionTitle: sectionTitle, returnAddress: returnAddress, CARD_OWN_MODALS: CARD_OWN_MODALS };
    return;
  }

  document.addEventListener('panel:fragment-loaded', function (e) {
    var body = e.target;
    var detail = e.detail || {};
    if (!body || body.id !== 'user-card-body' || !detail.ok) return;
    Array.prototype.forEach.call(body.querySelectorAll('form'), setReturn);
    var message = document.getElementById('user-msg-form');
    if (message) setReturn(message);
    var actions = rowActions(detail.button, body);
    if (!actions.length) return;
    var section = buildSection(document, sectionTitle(detail.button.getAttribute('data-card-context')), actions);
    // What can be done stands under what is known, just above the actions on the account itself.
    var groups = body.querySelectorAll('.card-group');
    var last = groups[groups.length - 1];
    if (last && last.querySelector('form')) last.before(section);
    else (body.querySelector('.user-card') || body).appendChild(section);
  });
})();
