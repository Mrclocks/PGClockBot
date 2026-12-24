/* A window opened from inside another window is one step further, not a new start (DESIGN_SYSTEM.md §6): the first one
   waits as it was, the second shows «برگشت» in place of ×, and every way of closing (button, outside, Escape, the
   phone's back) goes one step back. panel.js opens and closes the windows and calls this at both moments.

   The phone's back: each open window has one history entry of the same page. A window closed by its own button leaves
   its entry behind as a spare instead of moving through the history (that could cancel a page change that follows);
   the next window uses it, or the next back press passes over it. */
(function (root) {
  'use strict';

  var MENU_ID = 'modal-page-more';
  var CONFIRM_ID = 'modal-confirm';
  var CLOSERS = '[data-modal-close], [data-modal-close-strip], [data-modal-close-nav], [data-ssl-modal-close], [data-confirm-cancel]';
  var BACK_ICON = '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>';

  /** What moving from history entry ``from`` to ``to`` asks for while ``open`` windows are open. */
  function moveOf(from, to, open) {
    if (to >= from) return 'none';
    return open > to ? 'step' : 'again';
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { moveOf: moveOf };
    return;
  }

  var doc = root.document;
  var waiting = [];
  var openers = new WeakMap();
  var layers = [];
  var entry = depthOf(root.history.state);
  var lastHash = root.location.hash;

  function depthOf(state) {
    return (state && Number(state.panelWindows)) || 0;
  }

  /* A window the page itself opened (a ticket by its address) is that page: back leaves it like any page, unless
     something was typed in it. */
  function countsAsStep(el) {
    // A card beside its list covers nothing: back leaves the list, as it does without the card.
    if (el.hasAttribute('data-beside')) return false;
    return !el.hasAttribute('data-window-page') || el.hasAttribute('data-window-typed');
  }

  function openCount() {
    var open = Array.prototype.filter.call(doc.querySelectorAll('.ui-modal.open:not(.is-closing)'), countsAsStep).length;
    var held = waiting.filter(function (item) { return countsAsStep(item.el); }).length;
    return open + held + layers.filter(function (layer) { return layer.isOpen(); }).length;
  }

  function reserveEntries() {
    var open = openCount();
    while (entry < open) {
      entry += 1;
      root.history.pushState({ panelWindows: entry }, '', root.location.href);
    }
  }

  function scrollers(el) {
    return Array.prototype.filter.call(el.querySelectorAll('*'), function (node) { return node.scrollTop > 0; })
      .map(function (node) { return { node: node, top: node.scrollTop }; });
  }

  function addBackButton(el) {
    var head = el.querySelector('.ds-head-row') || el.querySelector('.ui-modal-head');
    if (!head || head.querySelector('.window-back')) return;
    var back = doc.createElement('button');
    back.type = 'button';
    back.className = 'icon-btn window-back';
    back.setAttribute('aria-label', 'برگشت');
    back.innerHTML = BACK_ICON;
    head.prepend(back);
  }

  /** The open window that should wait under ``el``: the one its opener stands in. A «⋯» menu never waits. */
  function hostOf(el, opener) {
    var host = opener && opener.closest ? opener.closest('.ui-modal.open') : null;
    return host && host !== el && host.id !== MENU_ID && host.id !== CONFIRM_ID ? host : null;
  }

  /** ``el`` opens over ``host``, which waits with its place and its text. */
  function hold(host, el) {
    // Opened again from further down: what stood on top of it is gone.
    var again = waiting.findIndex(function (item) { return item.el === el; });
    if (again >= 0) waiting.splice(again).forEach(function (item) { item.el.classList.remove('is-waiting'); });
    var active = doc.activeElement;
    if (active && host.contains(active)) active.blur();
    waiting.push({ el: host, scrolled: scrollers(host) });
    host.classList.remove('open', 'is-front');
    host.classList.add('is-waiting');
    host.hidden = true;
  }

  /** The window that was waiting is there again, as it was left. */
  function revealWaiting() {
    var item = waiting.pop();
    if (!item) return null;
    var el = item.el;
    el.hidden = false;
    el.classList.remove('is-waiting');
    // Settled: it was there all along, so it does not slide in again.
    el.classList.add('open', 'is-settled', 'is-back');
    item.scrolled.forEach(function (mark) { mark.node.scrollTop = mark.top; });
    return el;
  }

  function opened(el, opener) {
    if (el && el.id !== CONFIRM_ID) {
      if (opener) openers.set(el, opener);
      if (waiting.length) {
        addBackButton(el);
        el.classList.add('is-step');
      }
    }
    reserveEntries();
  }

  function closerOf(el) {
    return el.querySelector('.ui-modal-head :is(' + CLOSERS + ')') || el.querySelector(CLOSERS);
  }

  function stepBack() {
    var layer = layers.filter(function (item) { return item.isOpen(); }).pop();
    var open = Array.from(doc.querySelectorAll('.ui-modal.open:not(.is-closing)'));
    var top = open.sort(function (a, b) { return Number(a.style.zIndex) - Number(b.style.zIndex); }).pop();
    if (!top) {
      if (layer) layer.close();
      return;
    }
    var closer = closerOf(top);
    if (closer) closer.click();
  }

  root.addEventListener('popstate', function (event) {
    var to = depthOf(event.state);
    var hasNewHash = root.location.hash !== lastHash;
    lastHash = root.location.hash;
    var move = hasNewHash ? 'none' : moveOf(entry, to, openCount());
    entry = to;
    if (move === 'step') stepBack();
    else if (move === 'again') root.history.back();
  });

  doc.addEventListener('click', function (event) {
    var back = event.target.closest ? event.target.closest('.window-back') : null;
    if (!back) return;
    var closer = Array.prototype.find.call(back.closest('.ui-modal').querySelectorAll(CLOSERS), function (el) { return el !== back; });
    if (closer) closer.click();
  });

  doc.addEventListener('input', function (event) {
    var page = event.target.closest ? event.target.closest('.ui-modal[data-window-page]') : null;
    if (!page || page.hasAttribute('data-window-typed')) return;
    page.setAttribute('data-window-typed', '');
    reserveEntries();
  });

  doc.querySelectorAll('.ui-modal.open').forEach(function (el) {
    if (el.querySelector('[data-modal-close-nav]')) el.setAttribute('data-window-page', '');
  });

  root.panelWindows = {
    hostOf: hostOf,
    hold: hold,
    revealWaiting: revealWaiting,
    opened: opened,
    /** The button a window was opened with, or null. */
    openerOf: function (el) { return openers.get(el) || null; },
    waiting: function () { return waiting.map(function (item) { return item.el; }); },
    /** Something else that covers the page (the assistant): ``isOpen()`` and ``close()``. */
    addLayer: function (layer) { layers.push(layer); },
  };
})(typeof window !== 'undefined' ? window : globalThis);
