/* On a phone a sideways drag of the page opens the tab beside the open one (DESIGN_SYSTEM.md §7). A page is changed only by
   a drag that was meant: it starts away from the screen's edges, goes sideways from its first centimetre and passes a
   third of the screen. It may start anywhere under the header, also on the footer and the empty space of a short page;
   anything else is scrolling, and the page springs back. The change itself is a press of that tab.
   The panel's tabs are links to pages of their own; the Mini App hands ``attach`` its own strips. */
(function (root) {
  "use strict";

  // The phone's own «back» starts at the edge.
  const EDGE_PX = 28;
  // Before this much movement the direction is not known; after it, it is settled for the whole touch.
  const SETTLE_PX = 12;
  const SIDEWAYS_RATIO = 2;
  const PASS_SHARE = 1 / 3;
  // Where there is no tab the page gives a little and comes back.
  const END_GIVE = 0.18;
  const SLIDE_MS = 180;
  // Still here after this long: the change was refused (an upload is running), so the page comes back.
  const STAY_MS = 3000;

  /** "" while it is too early to say, then "side" or "scroll". */
  function directionOf(dx, dy) {
    if (Math.hypot(dx, dy) < SETTLE_PX) return "";
    return Math.abs(dx) >= SIDEWAYS_RATIO * Math.abs(dy) ? "side" : "scroll";
  }

  /** The place in the strip the drag leads to, or -1. In Persian the next tab stands to the left, so it is pulled in to the right. */
  function targetOf(active, count, dx, isRtl) {
    const step = (dx > 0) === isRtl ? 1 : -1;
    const target = active + step;
    return dx !== 0 && target >= 0 && target < count ? target : -1;
  }

  function isPassed(dx, width) { return Math.abs(dx) >= width * PASS_SHARE; }

  function startsAtEdge(x, width) { return x < EDGE_PX || x > width - EDGE_PX; }

  const OWN_DRAG = "input, textarea, select, [contenteditable], canvas, video, audio";

  function scrollsSideways(node, edge) {
    for (let at = node; at && at !== edge; at = at.parentElement) {
      if (at.scrollWidth > at.clientWidth + 1 && /auto|scroll/.test(root.getComputedStyle(at).overflowX)) return true;
    }
    return false;
  }

  /** Everything of the page under the strip: the header, the strip and the bottom bar stay where they are. */
  function partsUnder(strip, page) {
    const parts = [];
    for (let at = strip; at && at !== page; at = at.parentElement) {
      for (let next = at.nextElementSibling; next; next = next.nextElementSibling) parts.push(next);
    }
    return parts;
  }

  /**
   * ``find()`` gives the open page's { page, strip, tabs, active } or null when it has no tabs to drag; ``area`` is
   * where a drag may start, except on what ``ownDrag`` matches; ``canStart()`` refuses while something else is going on.
   */
  function attach({ area, find, ownDrag, canStart }) {
    const doc = root.document;
    const phone = root.matchMedia("(max-width: 900px) and (pointer: coarse)");
    const calm = root.matchMedia("(prefers-reduced-motion: reduce)");
    let drag = null;

    function mayStart(event) {
      const node = event.target;
      const selection = root.getSelection();
      return phone.matches && event.touches.length === 1 && area.contains(node) && !startsAtEdge(event.touches[0].clientX, root.innerWidth)
        && !(root.visualViewport && root.visualViewport.scale > 1.01) && !(selection && selection.type === "Range")
        && !node.closest(`${OWN_DRAG}, ${ownDrag}`) && !scrollsSideways(node, area) && canStart();
    }

    function show(dx) {
      drag.parts.forEach((part) => { part.style.transform = dx ? `translate3d(${Math.round(dx)}px, 0, 0)` : ""; });
    }

    function mark(tabs, target) { tabs.forEach((tab, index) => tab.classList.toggle("is-next", index === target)); }

    /** Back to rest, wherever the page was. */
    function rest({ page, tabs, parts }) {
      page.classList.remove("is-tab-slide");
      parts.forEach((part) => { part.style.transform = ""; part.style.opacity = ""; part.classList.remove("is-tab-part"); });
      mark(tabs, -1);
    }

    function release(target) {
      const held = drag;
      const { page, tabs, parts, dx } = held;
      page.classList.add("is-tab-slide");
      if (target < 0) {
        show(0);
        root.setTimeout(() => { if (!drag) rest(held); }, SLIDE_MS);
      } else {
        if (!calm.matches) parts.forEach((part) => { part.style.transform = `translate3d(${Math.sign(dx) * 100}%, 0, 0)`; part.style.opacity = "0"; });
        root.setTimeout(() => {
          tabs[target].click();
          root.setTimeout(() => { if (!drag) rest(held); }, STAY_MS);
        }, calm.matches ? 0 : SLIDE_MS);
      }
      drag = null;
    }

    function cancel() {
      if (!drag) return;
      if (drag.direction === "side") release(-1);
      else drag = null;
    }

    doc.addEventListener("touchstart", (event) => {
      cancel();
      if (!mayStart(event)) return;
      const found = find();
      if (!found || found.tabs.length < 2 || found.active < 0) return;
      const isRtl = root.getComputedStyle(found.strip).direction === "rtl";
      drag = { ...found, isRtl, x: event.touches[0].clientX, y: event.touches[0].clientY, dx: 0, direction: "", parts: [] };
    }, { passive: true });

    doc.addEventListener("touchmove", (event) => {
      if (!drag) return;
      if (event.touches.length !== 1) { cancel(); return; }
      const dx = event.touches[0].clientX - drag.x;
      if (!drag.direction) {
        drag.direction = directionOf(dx, event.touches[0].clientY - drag.y);
        if (drag.direction === "scroll") { drag = null; return; }
        if (!drag.direction) return;
        drag.parts = partsUnder(drag.strip, drag.page);
        drag.page.classList.remove("is-tab-slide");
        drag.parts.forEach((part) => part.classList.add("is-tab-part"));
      }
      drag.dx = dx;
      const target = targetOf(drag.active, drag.tabs.length, dx, drag.isRtl);
      if (!calm.matches) show(target < 0 ? dx * END_GIVE : dx);
      mark(drag.tabs, isPassed(dx, root.innerWidth) ? target : -1);
    }, { passive: true });

    doc.addEventListener("touchend", () => {
      if (!drag || drag.direction !== "side") { drag = null; return; }
      release(isPassed(drag.dx, root.innerWidth) ? targetOf(drag.active, drag.tabs.length, drag.dx, drag.isRtl) : -1);
    }, { passive: true });
    // The browser took the touch for its own scrolling.
    doc.addEventListener("touchcancel", cancel, { passive: true });
    // Shown again from the browser's memory, as it was left.
    root.addEventListener("pageshow", (event) => {
      const found = event.persisted ? find() : null;
      if (found) rest({ ...found, parts: partsUnder(found.strip, found.page) });
    });
    area.classList.add("has-tab-swipe");
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { directionOf, targetOf, isPassed, startsAtEdge };
    return;
  }

  root.TabSwipe = Object.freeze({ attach });

  /* ---------- the panel's pages ---------- */

  const doc = root.document;
  const page = doc.querySelector(".main-body");
  const area = page && page.closest(".main");
  const strip = page && page.querySelector(".section-tabs");
  const tabs = strip ? Array.from(strip.children) : [];
  const active = tabs.findIndex((tab) => tab.classList.contains("active"));
  // Tabs that only change a part of the page are buttons; those stay with a tap.
  if (!area || tabs.length < 2 || active < 0 || strip.closest(".ui-modal") || !tabs.every((tab) => tab.matches("a[href]"))) return;

  /* What was changed by hand and not sent yet. A setting that saves itself leaves the list once it is saved. */
  const unsaved = new Map();
  function noteChange(event) {
    const form = event.target.form;
    if (!event.isTrusted || !form || form.method !== "post" || form.closest(".ui-modal")) return;
    unsaved.set(form, (unsaved.get(form) || new Set()).add(event.target.name || event.target.id));
  }
  doc.addEventListener("input", noteChange, true);
  doc.addEventListener("change", noteChange, true);
  doc.addEventListener("panel:setting-saved", (event) => {
    const names = unsaved.get(event.target);
    if (names) names.delete(event.detail.name);
  }, true);
  doc.addEventListener("submit", (event) => unsaved.delete(event.target), true);
  function hasUnsaved() { return Array.from(unsaved.values()).some((names) => names.size > 0); }

  attach({
    area, find: () => ({ page, strip, tabs, active }), ownDrag: ".sales-plot, .section-tabs, .page-head, .topbar, .ui-modal",
    // A strip the sidebar stands in for is not in sight (panel-look.css): nothing would show where a swipe leads.
    canStart: () => strip.getClientRects().length > 0 && !hasUnsaved() && !doc.querySelector(".ui-modal.open, .table-list-sm.is-selecting"),
  });
})(typeof window !== "undefined" ? window : globalThis);
