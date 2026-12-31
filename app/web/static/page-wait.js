/* What the viewer sees between a tap and the next page (DESIGN_SYSTEM.md §7-1). The header and the menu turn to the
   next page at once; only a page that takes longer shows the grey places of its cards (page-wait.css), and the page
   itself is asked for in the same moment, so nothing here holds it back.

   WebKit (every iPhone browser) draws nothing more of a page once it is being left, so there the grey places are drawn
   with the tap, unless this page answered at once the last time. Everything here looks right standing still. */
(function (root) {
  "use strict";

  // A page that is here sooner than this never shows the grey places.
  const SHOW_AFTER_MS = 120;
  // A sent form mostly comes back to the same page: that page stays in sight longer.
  const SEND_AFTER_MS = 400;
  // A link that is still here after this long did not lead to a page (it was a file): the page comes back.
  const GIVE_UP_MS = 30000;
  const PAGES = "panel-pages";
  const PAGES_KEPT = 80;

  const BAR = (size) => `<span class="wait wait--${size}"></span>`;
  const LINE = '<div class="page-wait-row"><span class="page-wait-text">' + BAR("name") + BAR("note") + "</span>" + BAR("end") + "</div>";
  const TILE_LINE = '<div class="page-wait-row"><span class="tile wait-tile"></span><span class="page-wait-text">' + BAR("name") + BAR("note") + "</span></div>";
  const FIELD = '<div class="page-wait-field">' + BAR("short") + '<span class="page-wait-box"></span></div>';
  const CARD = (inside, extra = "") => `<div class="page-wait-card${extra}">${inside}</div>`;
  const TITLE = '<div class="page-wait-title">' + BAR("short") + "</div>";
  const FIGURE = CARD(BAR("short") + BAR("name"), " page-wait-figure");
  const TABS = '<div class="page-wait-tabs"></div>';
  const SEARCH = '<div class="page-wait-search"></div>';

  /** The few general shapes of a page. */
  const SHAPES = {
    home: CARD(TILE_LINE.repeat(4)) + CARD(BAR("short") + BAR("name") + '<span class="page-wait-chart"></span>', " page-wait-figure") + CARD(TILE_LINE.repeat(3)),
    list: TITLE + CARD(LINE.repeat(10)),
    figures: '<div class="page-wait-figures">' + FIGURE.repeat(4) + "</div>" + CARD(BAR("short") + '<span class="page-wait-chart is-tall"></span>', " page-wait-figure") + CARD(TILE_LINE.repeat(3)),
    menu: (TITLE + CARD(TILE_LINE.repeat(3))).repeat(4),
    form: (TITLE + CARD(FIELD.repeat(3), " page-wait-form")).repeat(2),
  };

  const LISTS = /^\/(users|customers|resellers|tickets|finance|plans|channels|broadcast|deposits|pg\/\w+)$/;
  const FIGURES = /^\/(dashboard|pg|my-subscription)$/;
  const MENUS = /^\/(store|panel-settings|tools|marketing|settings|pg\/structure)$/;
  const TABBED = /^\/(users|customers|resellers|tickets|plans|finance|pg|pg\/(users|nodes|structure))$/;
  const SEARCHED = /^\/(users|customers|finance|pg\/users)$/;

  /** ``{ shape, hasTabs, hasSearch }`` of a page that was not open in this browser tab before. */
  function guessPage(url) {
    const path = url.pathname.replace(/\/+$/, "") || "/home";
    const tab = url.searchParams.get("tab") || "";
    const isList = LISTS.test(path) && !MENUS.test(path) && tab !== "reports";
    const isMenu = MENUS.test(path) && ["", "system"].includes(tab);
    let shape = "form";
    if (path === "/home") shape = "home";
    else if (url.searchParams.has("settings")) return { shape, hasTabs: false, hasSearch: false };
    else if (FIGURES.test(path) || tab === "reports") shape = "figures";
    else if (isMenu) shape = "menu";
    else if (isList) shape = "list";
    return { shape, hasTabs: TABBED.test(path), hasSearch: isList && SEARCHED.test(path) };
  }

  /** One page keeps one name whatever is searched or sorted in it. */
  function pageKey(url) {
    const kept = ["tab", "settings"].map((key) => url.searchParams.get(key) || "").join("|");
    return `${url.pathname}|${kept}`;
  }

  /** Milliseconds from the tap to the grey places; ``last`` is how long this page took to answer the last time. */
  function waitBefore(stopsDrawing, last) {
    return stopsDrawing && !(last < SHOW_AFTER_MS) ? 0 : SHOW_AFTER_MS;
  }

  /** Safari, and every browser of an iPhone: Chrome and Edge elsewhere name Chrome too. */
  function isWebKit(agent) {
    return /AppleWebKit\//.test(agent) && !/Chrom(e|ium)\//.test(agent);
  }

  /** Where the cover starts and how tall it is, from the top of the screen: past both edges, within the page. */
  function coverPlace(top, height, scrolled, pageHeight) {
    const from = top > 0 ? top : Math.max(0 - scrolled, -height / 2);
    return { from, height: Math.max(0, Math.min(height * 1.5, pageHeight - scrolled) - from) };
  }

  /** ``pages`` with this one last; the oldest ones make room. */
  function withPage(pages, key, page) {
    const rest = (Array.isArray(pages) ? pages : []).filter((entry) => entry[0] !== key);
    return [...rest, [key, page]].slice(-PAGES_KEPT);
  }

  /** The link opens another page of the panel here, not a window, a file, another tab or a place on this page. */
  function opensPage(link, here) {
    if (!link || (link.target && link.target !== "_self")) return false;
    if (["download", "data-modal-open", "data-no-wait"].some((name) => link.hasAttribute(name))) return false;
    if (link.getAttribute("aria-disabled") === "true") return false;
    const raw = link.getAttribute("href");
    if (!raw || raw.startsWith("#")) return false;
    let url;
    try { url = new URL(raw, here); } catch (_) { return false; }
    const now = new URL(here);
    // A file is saved while this page stays.
    if (/\.[a-z0-9]{2,5}$/i.test(url.pathname)) return false;
    if (!/^https?:$/.test(url.protocol) || url.origin !== now.origin) return false;
    return !(url.hash && url.pathname === now.pathname && url.search === now.search);
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { guessPage, pageKey, withPage, opensPage, waitBefore, isWebKit, coverPlace, SHAPES, SHOW_AFTER_MS, SEND_AFTER_MS };
    return;
  }

  const doc = root.document;
  const cover = doc.getElementById("page-wait");
  const main = doc.querySelector(".main-body");
  const stopsDrawing = isWebKit(root.navigator.userAgent);
  let timers = [];
  let undo = [];

  function readPages() {
    try { return JSON.parse(root.sessionStorage.getItem(PAGES)) || []; } catch (_) { return []; }
  }

  function header() { return doc.querySelector('.main .page-head[data-page-head="capsule"]'); }

  function has(selector) {
    return Array.from(main.querySelectorAll(selector)).some((node) => !node.closest(".ui-modal") && node.getClientRects().length);
  }

  function shapeHere() {
    if (root.location.pathname === "/home") return "home";
    if (has("tbody tr")) return "list";
    if (has(".stat-card, .kpi, .home-dash")) return "figures";
    return has(".hub-row .tile") ? "menu" : "form";
  }

  /** How long this page took to answer, or nothing when it came from the browser's own store. */
  function answerTime() {
    const visit = root.performance.getEntriesByType("navigation")[0];
    return visit && visit.type === "navigate" && visit.responseStart > 0 ? Math.round(visit.responseStart) : undefined;
  }

  /** What this page is called and looks like, for the next time it is opened: a row or a card does not say it. */
  function rememberPage() {
    if (!main) {
      // The sign-in pages: what the last person opened is not kept for the next one.
      try { root.sessionStorage.removeItem(PAGES); } catch (_) { /* storage is off: nothing was kept */ }
      return;
    }
    const title = header() && header().querySelector("h1");
    if (!title) return;
    const page = {
      // Only what is in sight: a page in the menu has two names, one for each kind of screen (page_title).
      title: title.innerText.trim(),
      hasBack: Boolean(header().querySelector(".page-back")),
      shape: shapeHere(),
      hasTabs: has(".section-tabs"),
      hasSearch: has(".search-bar"),
      took: answerTime(),
    };
    try { root.sessionStorage.setItem(PAGES, JSON.stringify(withPage(readPages(), pageKey(new URL(root.location.href)), page))); } catch (_) { /* storage is off: the menu's own names are used */ }
  }

  /** The menu's own link to the same page, for a page opened from a row, a card or a tab. */
  function menuTwin(url, link) {
    if (link.closest(".area-nav, .bottom-dock-bar")) return link;
    return Array.from(doc.querySelectorAll(".area-nav a[href]")).find((item) => pageKey(new URL(item.href)) === pageKey(url)) || null;
  }

  /** The row the menu lights for ``url``: the pressed row, or under a pressed area the one of its pages that opens. */
  function openRow(url, pressed) {
    const group = pressed.closest(".area-group");
    if (!group) return null;
    return Array.from(group.querySelectorAll(".area-page")).find((item) => new URL(item.href).pathname === url.pathname && (item === pressed || pressed.classList.contains("area-item"))) || null;
  }

  /** The page a link opens: as it was last seen, or as the menu calls it. ``title`` is "" while nobody knows it. */
  function pageOf(url, link) {
    const known = readPages().find((entry) => entry[0] === pageKey(url));
    if (known) return known[1];
    const page = { title: "", hasBack: true, ...guessPage(url) };
    const pressed = link && menuTwin(url, link);
    const twin = pressed && (openRow(url, pressed) || pressed);
    const words = twin && twin.querySelector(".area-label, .bottom-dock-label");
    if (!words) return page;
    const group = twin.closest(".area-group");
    const isRow = twin.classList.contains("area-page");
    // The pages of an area with a list of its own stand behind that list; on a phone the others are tabs under its name.
    page.hasBack = isRow && /^\/(store|panel-settings)$/.test(group.querySelector(".area-item").getAttribute("href"));
    page.title = (isRow && !page.hasBack && !group.getClientRects().length ? group.querySelector(".area-label") : words).textContent.trim();
    return page;
  }

  function change(node, apply, revert) {
    apply(node);
    undo.push(() => revert(node));
  }

  function setClass(node, name, on) {
    if (node.classList.contains(name) === on) return;
    change(node, () => node.classList.toggle(name, on), () => node.classList.toggle(name, !on));
  }

  /** The header of the next page: its title and arrow in the same capsule, without this page's buttons. */
  function turnHeader(url, link, page) {
    const head = header();
    if (!head) return;
    const { title, hasBack } = page;
    const next = head.cloneNode(true);
    next.querySelectorAll("[id]").forEach((node) => node.removeAttribute("id"));
    next.querySelectorAll(".page-head-actions, .page-head-note, .page-back").forEach((node) => node.remove());
    const words = next.querySelector("h1");
    words.textContent = title;
    if (!title) words.innerHTML = BAR("name");
    next.classList.toggle("page-head--detail", hasBack);
    next.toggleAttribute("data-phone-brand", url.pathname === "/home");
    if (hasBack) next.querySelector(".page-head-main").prepend(doc.getElementById("page-wait-back").content.cloneNode(true));
    const picture = next.querySelector(".page-title-ico");
    if (picture && title !== head.querySelector("h1").innerText.trim()) {
      const twin = link && menuTwin(url, link);
      const known = twin && (twin.closest(".area-group") || twin).querySelector(".tile svg, .nav-ico");
      const inside = picture.matches("svg") ? picture : picture.querySelector("svg");
      if (known && inside) inside.replaceChildren(...Array.from(known.cloneNode(true).childNodes));
      else picture.remove();
    }
    head.replaceWith(next);
    undo.push(() => next.replaceWith(head));
  }

  /** The light of the menu and of a strip of tabs goes to what was pressed. */
  function turnMenu(url, link) {
    const bar = link.closest(".bottom-dock-bar");
    if (bar) bar.querySelectorAll(".bottom-dock-item").forEach((item) => setClass(item, "is-active", item === link));
    const strip = link.closest(".section-tabs");
    if (strip) strip.querySelectorAll("a").forEach((tab) => setClass(tab, "active", tab === link));
    const twin = menuTwin(url, link);
    const group = twin && twin.closest(".area-group");
    if (!group) return;
    const nav = group.closest(".area-nav");
    const page = openRow(url, twin);
    nav.querySelectorAll(".area-group").forEach((other) => {
      const isHere = other === group;
      const item = other.querySelector(".area-item");
      setClass(item, "is-active", isHere);
      setClass(item, "has-page", isHere && Boolean(page));
      other.querySelectorAll(".area-page").forEach((row) => setClass(row, "is-active", row === page));
      const pages = other.querySelector(".area-pages");
      const toggle = other.querySelector(".area-toggle");
      if (!pages || pages.hidden === !isHere) return;
      change(pages, () => { pages.hidden = !isHere; toggle.setAttribute("aria-expanded", String(isHere)); },
        () => { pages.hidden = isHere; toggle.setAttribute("aria-expanded", String(!isHere)); });
    });
  }

  /** The top of what follows ``node``; the margins between the two are already in it. */
  function topAfter(node) {
    let next = node.nextElementSibling;
    while (next && !next.getClientRects().length) next = next.nextElementSibling;
    return next && next.getBoundingClientRect().top;
  }

  /** Where the page's own content starts, as if it were not scrolled. */
  function contentTop() {
    const scrolled = main.closest(".main").scrollTop + root.scrollY;
    const after = header() && topAfter(header());
    if (after) return after + scrolled;
    return main.getBoundingClientRect().top + scrolled + parseFloat(root.getComputedStyle(main).paddingTop);
  }

  /** The corner an absolute part of the page is placed from. */
  function originOf(node) {
    const parent = node.offsetParent && root.getComputedStyle(node.offsetParent).position !== "static" ? node.offsetParent : doc.documentElement;
    return parent.getBoundingClientRect();
  }

  function draw(page, strip, isSent) {
    if (isSent && doc.querySelector(".ui-modal.open")) {
      change(doc.documentElement, (node) => node.setAttribute("data-page-sent", ""), (node) => node.removeAttribute("data-page-sent"));
      return;
    }
    const column = main.getBoundingClientRect();
    const frame = main.closest(".main").getBoundingClientRect();
    const padding = root.getComputedStyle(main);
    // Under a strip that is in sight the header and the tabs stay; elsewhere the cover starts behind the header.
    const isUnderStrip = Boolean(strip) && strip.getBoundingClientRect().top > 0;
    const top = isUnderStrip ? topAfter(strip) || strip.getBoundingClientRect().bottom : contentTop();
    cover.hidden = false;
    const isPart = root.getComputedStyle(cover).position === "absolute";
    const place = isPart ? coverPlace(isUnderStrip ? top : 0, root.innerHeight, root.scrollY, doc.documentElement.scrollHeight)
      : { from: isUnderStrip ? top : 0, height: root.innerHeight - (isUnderStrip ? top : 0) };
    const origin = isPart ? originOf(cover) : { left: 0, top: 0 };
    cover.style.left = `${frame.left - origin.left}px`;
    cover.style.width = `${frame.width}px`;
    cover.style.top = `${place.from - origin.top}px`;
    cover.style.height = `${place.height}px`;
    const body = cover.firstElementChild;
    body.style.marginInlineStart = `${frame.right - column.right + parseFloat(padding.paddingRight)}px`;
    body.style.width = `${column.width - parseFloat(padding.paddingLeft) - parseFloat(padding.paddingRight)}px`;
    body.style.paddingTop = isUnderStrip ? "0" : `${top - place.from}px`;
    body.innerHTML = (page.hasTabs && !isUnderStrip ? TABS : "") + (page.hasSearch ? SEARCH : "") + (SHAPES[page.shape] || SHAPES.form);
  }

  function stop() {
    timers.forEach(root.clearTimeout);
    timers = [];
    undo.reverse().forEach((revert) => revert());
    undo = [];
    if (cover) cover.hidden = true;
  }

  /** The next page was asked for: ``to`` is its address, or nothing for a form that is on its way. */
  function start(to, link) {
    stop();
    if (!cover || !main) return;
    const url = new URL(to || root.location.href, root.location.href);
    const page = pageOf(url, link);
    if (to) {
      turnHeader(url, link, page);
      if (link) turnMenu(url, link);
    }
    const strip = link && link.closest(".section-tabs");
    const after = to ? waitBefore(stopsDrawing, page.took) : SEND_AFTER_MS;
    if (after) timers = [root.setTimeout(() => draw(page, strip, !to), after)];
    else draw(page, strip, false);
    // A form that takes this long is still at work: its page never comes back to be sent twice.
    if (to) timers.push(root.setTimeout(stop, GIVE_UP_MS));
  }

  /** Opens ``href`` once what the tap changed is painted: WebKit draws nothing more after that. */
  function go(href, link) {
    start(href, link);
    root.requestAnimationFrame(() => root.setTimeout(() => root.location.assign(href), 0));
  }

  root.panelWait = { start, stop, go };

  doc.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest && event.target.closest("a[href]");
    if (!opensPage(link, root.location.href)) return;
    event.preventDefault();
    go(link.href, link);
  }, true);

  doc.addEventListener("submit", (event) => {
    const form = event.target;
    if (event.defaultPrevented || !form || form.tagName !== "FORM") return;
    if ((form.target && form.target !== "_self") || form.hasAttribute("data-no-wait")) return;
    // A form that asks first only opens the question; the answer starts the wait (submitFormPost).
    if (form.hasAttribute("data-confirm") || form.id === "confirm-form") return;
    start();
    // A later listener (the Persian validator, an upload) may still stop the form; then no page follows.
    root.setTimeout(() => { if (event.defaultPrevented) stop(); }, 0);
  }, true);

  root.addEventListener("pageshow", stop);
  root.addEventListener("pagehide", stop);
  root.addEventListener("popstate", stop);
  rememberPage();
})(typeof window !== "undefined" ? window : globalThis);
