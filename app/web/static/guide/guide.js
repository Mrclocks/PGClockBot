(function () {
  'use strict';

  document.querySelectorAll('[data-panel-path]').forEach(function (el) {
    var path = el.getAttribute('data-panel-path') || '';
    if (!path) return;
    if (location.pathname.indexOf('/help') === 0 || location.pathname.indexOf('/static/guide') === 0) {
      el.setAttribute('href', path);
    } else {
      el.setAttribute('title', 'این مسیر را در وب‌پنل خودتان باز کنید');
      el.addEventListener('click', function (e) {
        e.preventDefault();
        try {
          navigator.clipboard.writeText(path);
          var label = el.querySelector('span') || el;
          var old = label.textContent;
          label.textContent = 'مسیر کپی شد';
          setTimeout(function () { label.textContent = old; }, 1600);
        } catch (err) {
          window.prompt('مسیر صفحه در وب‌پنل:', path);
        }
      });
    }
  });

  /* Resolve asset root from guide.js so search links work from nested pages */
  var guideRoot = '';
  (function () {
    var base = document.querySelector('script[src*="guide.js"]');
    if (base && base.getAttribute('src')) {
      guideRoot = base.getAttribute('src').replace(/guide\.js.*$/, '');
    }
  })();

  function resolveGuideHref(href) {
    href = String(href || '');
    if (!href) return guideRoot || './';
    if (/^(https?:|mailto:|tel:|#|\/)/i.test(href)) return href;
    return guideRoot + href.replace(/^\.\//, '');
  }

  /* On its own domain the guide has no panel to go back to */
  var home = document.querySelector('[data-panel-home]');
  if (home && location.pathname.indexOf('/help') !== 0 && location.pathname.indexOf('/static/guide') !== 0) home.remove();

  /* A copy button above every command */
  if (navigator.clipboard) {
    document.querySelectorAll('.guide-content pre').forEach(function (pre) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'guide-copy';
      btn.textContent = 'کپی';
      btn.addEventListener('click', function () {
        navigator.clipboard.writeText(pre.textContent).then(function () {
          btn.textContent = 'کپی شد';
          setTimeout(function () { btn.textContent = 'کپی'; }, 1600);
        });
      });
      pre.insertAdjacentElement('afterend', btn);
    });
  }

  /* A link to a question opens its answer */
  function openTarget() {
    var id = decodeURIComponent(location.hash.slice(1));
    var el = id && document.getElementById(id);
    if (el && el.tagName === 'DETAILS') el.open = true;
  }
  window.addEventListener('hashchange', openTarget);
  openTarget();

  var page = document.documentElement;

  /* The list of topics opens over the page; without this script its button leads to the list page. */
  (function () {
    var nav = document.getElementById('guide-nav');
    var button = document.querySelector('[data-guide-menu]');
    var wide = window.matchMedia('(min-width: 1000px)');
    if (!nav || !button) return;
    var behind = Array.prototype.slice.call(document.querySelectorAll('.guide-topbar, .guide-main'));
    button.setAttribute('role', 'button');
    button.setAttribute('aria-expanded', 'false');
    function setMenu(open) {
      page.classList.toggle('is-menu', open);
      button.setAttribute('aria-expanded', open ? 'true' : 'false');
      behind.forEach(function (el) { el.inert = open; });
      if (!open) return button.focus({ preventScroll: true });
      var current = nav.querySelector('.is-active');
      if (current) nav.scrollTop = current.offsetTop - nav.clientHeight / 2;
      nav.focus({ preventScroll: true });
    }
    button.addEventListener('click', function (e) { e.preventDefault(); setMenu(true); });
    document.querySelectorAll('[data-guide-menu-close]').forEach(function (el) {
      el.addEventListener('click', function () { setMenu(false); });
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && page.classList.contains('is-menu')) setMenu(false);
    });
    wide.addEventListener('change', function () { if (page.classList.contains('is-menu')) setMenu(false); });
  })();

  var input = document.getElementById('guide-search-input');
  var panel = document.getElementById('guide-search-panel');
  if (!input || !panel) return;

  function setSearching(on) {
    page.classList.toggle('is-searching', on);
    if (on) return input.focus();
    input.value = '';
    setOpen(false);
    input.blur();
  }
  document.querySelector('.guide-search-toggle').addEventListener('click', function () { setSearching(true); });
  document.querySelector('.guide-search-close').addEventListener('click', function () { setSearching(false); });

  var indexPromise = null;
  function loadIndex() {
    if (!indexPromise) {
      indexPromise = fetch(guideRoot + 'search-index.json', { credentials: 'same-origin' })
        .then(function (r) { return r.json(); })
        .catch(function () { return []; });
    }
    return indexPromise;
  }

  function normalize(s) {
    return String(s || '')
      .toLowerCase()
      .replace(/ي/g, 'ی')
      .replace(/ك/g, 'ک')
      .replace(/[\u064B-\u065F\u0654]/g, '')
      .replace(/\u200c/g, ' ')
      .trim();
  }

  function scoreItem(q, item) {
    var nq = normalize(q);
    if (!nq) return 0;
    var title = normalize(item.title);
    var summary = normalize(item.summary);
    var body = normalize(item.body);
    var aliases = normalize((item.aliases || []).join(' '));
    var s = 0;
    if (title === nq) s += 100;
    if (title.indexOf(nq) === 0) s += 80;
    if (title.indexOf(nq) >= 0) s += 50;
    if (aliases.indexOf(nq) >= 0) s += 45;
    if (summary.indexOf(nq) >= 0) s += 25;
    nq.split(/\s+/).forEach(function (part) {
      if (part.length < 2) return;
      if (title.indexOf(part) >= 0) s += 12;
      if (aliases.indexOf(part) >= 0) s += 10;
      if (summary.indexOf(part) >= 0) s += 6;
      if (body.indexOf(part) >= 0) s += 3;
    });
    return s;
  }

  function setOpen(open) {
    panel.classList.toggle('is-open', open);
    input.setAttribute('aria-expanded', open ? 'true' : 'false');
  }

  var active = -1;
  function render(hits) {
    panel.innerHTML = '';
    if (!hits.length) {
      panel.innerHTML = '<div class="guide-search-empty">نتیجه‌ای پیدا نشد. کلمه ساده‌تری مثل «رسید» یا «پلن» را امتحان کنید.</div>';
      setOpen(true);
      return;
    }
    hits.slice(0, 8).forEach(function (h, i) {
      var a = document.createElement('a');
      a.className = 'guide-search-hit' + (i === active ? ' is-active' : '');
      a.href = resolveGuideHref(h.href);
      a.setAttribute('role', 'option');
      /* The icon is the build's own drawing; the words are only ever text. */
      a.innerHTML = '<span class="guide-tile" aria-hidden="true"></span><div class="guide-search-copy"><strong></strong><span></span></div>';
      a.firstChild.classList.add('guide-tile--' + (h.tone || 'blue'));
      a.firstChild.innerHTML = h.icon || '';
      a.querySelector('strong').textContent = h.title;
      a.querySelector('.guide-search-copy span').textContent = (h.group ? h.group + ' · ' : '') + (h.summary || '');
      panel.appendChild(a);
    });
    setOpen(true);
  }

  function runSearch() {
    var q = input.value.trim();
    active = -1;
    if (!q) {
      setOpen(false);
      panel.innerHTML = '';
      return;
    }
    loadIndex().then(function (items) {
      var ranked = items
        .map(function (it) { return { it: it, s: scoreItem(q, it) }; })
        .filter(function (x) { return x.s > 0; })
        .sort(function (a, b) { return b.s - a.s; })
        .map(function (x) { return x.it; });
      render(ranked);
    });
  }

  var timer = null;
  input.addEventListener('input', function () {
    clearTimeout(timer);
    timer = setTimeout(runSearch, 120);
  });
  input.addEventListener('keydown', function (e) {
    var hits = panel.querySelectorAll('.guide-search-hit');
    if (e.key === 'Escape') {
      setSearching(false);
      return;
    }
    if (!hits.length) return;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      active = Math.min(hits.length - 1, active + 1);
      hits.forEach(function (h, i) { h.classList.toggle('is-active', i === active); });
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      active = Math.max(0, active - 1);
      hits.forEach(function (h, i) { h.classList.toggle('is-active', i === active); });
    } else if (e.key === 'Enter') {
      e.preventDefault();
      location.href = hits[Math.max(0, active)].href;
    }
  });
  document.addEventListener('click', function (e) {
    if (!e.target.closest('.guide-search') && page.classList.contains('is-searching')) setSearching(false);
    else if (!e.target.closest('.guide-search')) setOpen(false);
  });
})();
