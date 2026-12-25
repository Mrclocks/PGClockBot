/* The header's back arrow leads to the page this one was opened from (DESIGN_SYSTEM.md §7).

   The server gives every page behind another one its usual parent; that stays the answer for a page opened from the
   menu, from a link outside the panel or without scripts. Otherwise the way here is remembered for this browser tab: a
   page without an arrow starts a new way, a page met before cuts the way back to it, and saving a form, changing a
   filter or switching a tab never adds a step. */
(function (root) {
  "use strict";

  const TRAIL = "panel-trail";
  const STEP = "panel-step";
  const LONGEST = 30;
  // Messages shown once: they do not come back with the page.
  const ONCE = ["ok", "err", "error", "saved", "form_err", "_"];
  const MENUS = ".area-nav, .bottom-dock";
  const STRIPS = ".section-tabs";

  /** Two addresses of one page: the same path under the same title, or the same path right after its form was sent. */
  function isSame(a, b, step) {
    return a.path === b.path && (a.title === b.title || step === "form");
  }

  /**
   * The way here after opening ``page`` ({ path, href, title, back }, ``back`` its usual parent or "").
   * ``step`` is how it was opened: "menu", "strip" (a tab beside the last page), "up" (the arrow
   * itself), "form", or "" for a link.
   */
  function follow(trail, page, step) {
    if (!page.back) return [page];
    if (step === "menu") return [page];
    const met = trail.findLastIndex((entry) => isSame(entry, page, step));
    if (met >= 0) return [...trail.slice(0, met), page];
    const last = trail[trail.length - 1];
    // A sent form that leads somewhere new is done with, unless it stood on the new page's own parent (a list).
    const isDone = step === "strip" || step === "up" || (step === "form" && last && last.path !== page.back.split(/[?#]/)[0]);
    return [...(isDone ? trail.slice(0, -1) : trail), page].slice(-LONGEST);
  }

  /** The address to come back to: this page as it is, without the messages it showed. */
  function cleanHref(location) {
    const url = new URL(location.href);
    ONCE.forEach((key) => url.searchParams.delete(key));
    return url.pathname + url.search;
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { cleanHref, follow };
    return;
  }

  const doc = root.document;

  function read(key) {
    try { return JSON.parse(root.sessionStorage.getItem(key)); } catch (_) { return null; }
  }
  function write(key, value) {
    try { root.sessionStorage.setItem(key, JSON.stringify(value)); } catch (_) { /* private mode: the usual parent stays */ }
  }

  const arrow = doc.querySelector(".page-head .page-back");
  const heading = doc.querySelector(".page-head h1");
  if (!heading) return;
  const usual = arrow ? arrow.getAttribute("href") : "";
  const label = arrow ? arrow.getAttribute("aria-label") : "";

  function arrive(step) {
    const page = { path: root.location.pathname, href: cleanHref(root.location), title: heading.textContent.trim(), back: usual };
    const known = read(TRAIL);
    const trail = follow(Array.isArray(known) ? known : [], page, step);
    write(TRAIL, trail);
    write(STEP, null);
    if (!arrow) return;
    const from = trail[trail.length - 2];
    const isOurs = from && /^\/(?!\/)/.test(from.href);
    arrow.href = isOurs ? from.href : usual;
    arrow.setAttribute("aria-label", isOurs ? `بازگشت به ${from.title}` : label);
  }

  /** The page may have changed its own address (a filter, a closed window) since it was opened. */
  function leave() {
    const trail = read(TRAIL);
    const last = Array.isArray(trail) && trail[trail.length - 1];
    if (!last || last.path !== root.location.pathname) return;
    last.href = cleanHref(root.location);
    write(TRAIL, trail);
  }

  // A form sent by a script tells nobody; what it leaves is an answer that came through a redirect.
  function unannounced() {
    const [visit] = root.performance.getEntriesByType("navigation");
    return visit && visit.redirectCount ? "form" : "";
  }

  arrive(read(STEP) ?? unannounced());
  root.addEventListener("pagehide", leave);
  // Shown again from the browser's memory: the way has gone on without this page.
  root.addEventListener("pageshow", (event) => { if (event.persisted) arrive(""); });
  root.addEventListener("click", (event) => {
    const link = event.target.closest && event.target.closest("a[href]");
    if (!link) return;
    leave();
    const kinds = [[".page-back", "up"], [MENUS, "menu"], [STRIPS, "strip"]];
    write(STEP, (kinds.find(([where]) => link.closest(where)) || ["", ""])[1]);
  }, true);
  root.addEventListener("submit", (event) => {
    if (!event.defaultPrevented) write(STEP, String(event.target.method).toLowerCase() === "post" ? "form" : "");
  });
})(typeof window !== "undefined" ? window : globalThis);
