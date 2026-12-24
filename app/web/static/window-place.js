/* Saving never moves the person (DESIGN_SYSTEM.md §6): after a POST the page comes back with its scroll, the windows
   that were open under the one that was sent, and text that was typed in them. The server side keeps the address
   (app/api/keep_place.py). What is remembered lives in sessionStorage of this tab, for one answer only. */
(function (root) {
  'use strict';

  var KEY = 'panel-place';
  var FRESH_MS = 60000;
  var STEP_WAIT_MS = 8000;
  var CONFIRM_ID = 'modal-confirm';
  var ANSWER_KEYS = ['ok', 'saved', 'msg', 'err', '_', 'edit', 'uid', 'modal', 'form_err', 'card'];
  // Never written down, not even for this tab.
  var OPENER_KEYS = /^data-(?!copy)/;
  // The key of a list row (row-card.js): a «card» of the page, not of a bank.
  var ROW_KEY = 'data-row-card';
  var SECRET = /pass|token|secret|key|card|iban|sheba|csrf/i;
  var PLAIN_TYPES = ['text', 'search', 'number', 'tel', 'url', 'email', 'textarea', 'select-one', 'checkbox', 'radio'];

  /** The page itself: its path and its filters, without what an answer adds. */
  function pageOf(href) {
    var url = new URL(href);
    ANSWER_KEYS.forEach(function (key) { url.searchParams.delete(key); });
    url.searchParams.sort();
    return url.pathname + url.search;
  }

  /** Did the action go through? null when the address carries no answer. */
  function answerOf(href) {
    var params = new URL(href).searchParams;
    if (params.has('err')) return 'err';
    return params.has('ok') || params.has('saved') ? 'ok' : null;
  }

  /** The windows to open again. Refused: all of them. Done: the ones under the sent window; a card shows its own news. */
  function windowsAfter(place, answer) {
    if (answer === 'err') return place.windows;
    if (place.isGone) return [];
    return place.isCard ? place.windows : place.windows.slice(0, -1);
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { pageOf: pageOf, answerOf: answerOf, windowsAfter: windowsAfter, SECRET: SECRET };
    return;
  }

  var doc = root.document;

  function isChanged(field) {
    if (field.type === 'checkbox' || field.type === 'radio') return field.checked !== field.defaultChecked;
    if (field.type === 'select-one') {
      return Array.prototype.some.call(field.options, function (option) { return option.selected !== option.defaultSelected; });
    }
    return field.value !== field.defaultValue;
  }

  /** The opener's own data attributes: enough to find it again, or to press one like it. */
  function describe(opener) {
    if (!opener) return null;
    var pairs = Array.prototype.filter.call(opener.attributes, function (attribute) {
      return attribute.name === ROW_KEY || (OPENER_KEYS.test(attribute.name) && !SECRET.test(attribute.name));
    }).map(function (attribute) { return [attribute.name, attribute.value]; });
    return pairs.length ? pairs : null;
  }

  function typedIn(node, sent) {
    return Array.prototype.filter.call(node.querySelectorAll('input[name], textarea[name], select[name]'), function (field) {
      return PLAIN_TYPES.indexOf(field.type) >= 0 && !SECRET.test(field.name) && field.form && field.form.method === 'post' && isChanged(field);
    }).map(function (field) {
      return {
        action: field.form.getAttribute('action'), name: field.name, value: field.value,
        type: field.type, checked: Boolean(field.checked), isSent: field.form === sent,
      };
    });
  }

  function writeBack(node, typed) {
    // The unsaved check (modal-unsaved.js) takes the saved state when a field is first touched.
    var first = typed.length ? node.querySelector('form [name]') : null;
    if (first) first.dispatchEvent(new Event('focusin', { bubbles: true }));
    typed.forEach(function (saved) {
      var field = Array.prototype.find.call(node.querySelectorAll('[name]'), function (el) {
        return el.name === saved.name && el.type === saved.type && el.form && el.form.getAttribute('action') === saved.action
          && (saved.type !== 'radio' || el.value === saved.value);
      });
      if (!field) return;
      if (saved.type === 'checkbox' || saved.type === 'radio') field.checked = saved.checked;
      else field.value = saved.value;
      field.dispatchEvent(new Event(saved.type === 'select-one' ? 'change' : 'input', { bubbles: true }));
    });
  }

  function mainScroller() {
    var main = doc.querySelector('.main');
    return main && main.scrollHeight > main.clientHeight + 1 && getComputedStyle(main).overflowY !== 'visible' ? main : null;
  }

  function openWindows(form) {
    var stack = root.panelWindows ? root.panelWindows.waiting() : [];
    var sent = form.closest('.ui-modal');
    return sent && sent.id !== CONFIRM_ID ? stack.concat(sent) : stack;
  }

  function remember(form) {
    if (form.method !== 'post' || form.id === 'confirm-form' || form.hasAttribute('data-native-post')) return;
    var windows = openWindows(form);
    var last = windows[windows.length - 1];
    var scroller = mainScroller();
    var place = {
      at: Date.now(),
      page: pageOf(root.location.href),
      scroll: scroller ? scroller.scrollTop : root.scrollY,
      isGone: form.hasAttribute('data-window-gone'),
      isCard: Boolean(last && last.hasAttribute('data-window-card')),
      windows: windows.map(function (el) {
        return {
          id: el.id, opener: describe(root.panelWindows.openerOf(el)), isPage: el.hasAttribute('data-window-page'),
          sections: Array.prototype.map.call(el.querySelectorAll('details'), function (part) { return part.open; }),
          scroll: (el.querySelector('.ui-modal-scroll') || el).scrollTop, typed: typedIn(el, form),
        };
      }),
    };
    try { root.sessionStorage.setItem(KEY, JSON.stringify(place)); } catch (error) { /* full or switched off: the page still works */ }
  }

  function hasPlace() {
    try { return root.sessionStorage.getItem(KEY) !== null; } catch (error) { return false; }
  }

  function takePlace() {
    var raw = null;
    try {
      raw = root.sessionStorage.getItem(KEY);
      root.sessionStorage.removeItem(KEY);
    } catch (error) { return null; }
    var place = raw ? JSON.parse(raw) : null;
    return place && Date.now() - place.at < FRESH_MS && place.page === pageOf(root.location.href) ? place : null;
  }

  function attributeOf(step, name) {
    var pair = step.opener.find(function (item) { return item[0] === name; });
    return pair ? pair[1] : null;
  }

  function openerFor(step, under) {
    var selector = step.opener.map(function (pair) { return '[' + pair[0] + '="' + root.CSS.escape(pair[1]) + '"]'; }).join('');
    var same = (under || doc).querySelector(selector);
    if (same || under) return same;
    // The row moved to another page of the list: the window opens all the same.
    var button = doc.createElement('button');
    button.type = 'button';
    button.hidden = true;
    step.opener.forEach(function (pair) { button.setAttribute(pair[0], pair[1]); });
    doc.body.appendChild(button);
    setTimeout(function () { button.remove(); }, 0);
    return button;
  }

  function until(find) {
    return new Promise(function (resolve) {
      var end = Date.now() + STEP_WAIT_MS;
      (function look() {
        var found = find();
        if (found || Date.now() > end) { resolve(found || null); return; }
        setTimeout(look, 50);
      })();
    });
  }

  function isLoaded(step, el) {
    var target = step.opener && doc.getElementById(attributeOf(step, 'data-modal-load-target') || '');
    return !target || !target.hasAttribute('data-loading');
  }

  async function reopen(steps, isDone) {
    var under = null;
    for (var i = 0; i < steps.length; i += 1) {
      var step = steps[i];
      var el = doc.getElementById(step.id);
      if (!el) return;
      if (!step.isPage) {
        var from = under;
        var opener = await until(function () { return openerFor(step, from); });
        if (!opener) return;
        opener.click();
        // It was there a moment ago: it does not slide in again.
        el.classList.add('is-settled', 'is-back');
      }
      if (!(await until(function () { return el.classList.contains('open') && isLoaded(step, el); }))) return;
      el.querySelectorAll('details').forEach(function (part, index) { if (step.sections[index]) part.open = true; });
      writeBack(el, step.typed.filter(function (saved) { return !(isDone && saved.isSent); }));
      (el.querySelector('.ui-modal-scroll') || el).scrollTop = step.scroll;
      under = el;
    }
  }

  /* The answer stands above everything, where the person is looking, not at the top of a page scrolled away. */
  function floatAnswer(flash) {
    flash.classList.add('is-floating');
    doc.body.appendChild(flash);
    if (!flash.classList.contains('err')) return;
    var close = doc.createElement('button');
    close.type = 'button';
    close.className = 'icon-btn flash-close';
    close.setAttribute('aria-label', 'بستن پیام');
    close.innerHTML = '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>';
    close.addEventListener('click', function () { flash.remove(); });
    flash.appendChild(close);
  }

  async function comeBack() {
    var place = takePlace();
    var answer = answerOf(root.location.href);
    if (!place || !answer) return;
    var steps = windowsAfter(place, answer);
    // A window its page opened by itself is opened by its page again, if at all.
    if (steps.some(function (step) { return !step.isPage && !step.opener; })) steps = [];
    var flash = doc.querySelector('.main-body > .flash.' + answer);
    if (flash && (steps.length || place.scroll > 0)) floatAnswer(flash);
    // After the message left the page's flow: it stood above the list and pushed it down.
    var scroller = mainScroller();
    if (scroller) scroller.scrollTop = place.scroll;
    else root.scrollTo(0, place.scroll);
    if (!steps.length) return;
    await reopen(steps, answer === 'ok');
  }

  doc.addEventListener('submit', function (event) {
    if (!event.defaultPrevented && event.target instanceof HTMLFormElement) remember(event.target);
  });
  root.panelPlace = { remember: remember, isReturning: Boolean(answerOf(root.location.href) && hasPlace()) };
  // After panel_ok_flash.js has found the message where the page wrote it.
  doc.addEventListener('DOMContentLoaded', function () { setTimeout(comeBack, 0); });
})(typeof window !== 'undefined' ? window : globalThis);
