/* The dim behind a phone's open window is a part of the page, not a fixed layer (phone-windows.css says why). This keeps
   it on the piece of the page that is in sight, and puts the page back where it was once the window is gone: the
   on-screen keyboard of a window's field moves the page under it. */
(function (root) {
  "use strict";

  // The dim reaches this part of a screen past both edges: under the clock, and under the browser's toolbar.
  const REACH = 0.5;
  // The keyboard is on its way down for about this long and moves the page once more while it goes.
  const KEYBOARD_LEAVES_MS = 400;

  /** ``{ top, height }`` of the dim on the page for a screen of ``height`` scrolled to ``scrolled``. */
  function dimPlace(scrolled, height) {
    const top = Math.max(0, Math.round(scrolled - height * REACH));
    return { top, height: Math.round(scrolled + height * (1 + REACH)) - top };
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { dimPlace };
    return;
  }

  const doc = root.document;
  const html = doc.documentElement;
  const dims = doc.querySelector(".page-dims");
  const phone = root.matchMedia("(max-width: 900px)");
  let keptScroll = null;
  let late = 0;

  function isOpen() {
    return html.classList.contains("asst-open") || Boolean(doc.querySelector(".ui-modal.open:not([data-beside])"));
  }

  function place() {
    if (!dims || !phone.matches || !isOpen()) return;
    const { top, height } = dimPlace(root.scrollY, root.innerHeight);
    dims.style.setProperty("--dim-top", `${top}px`);
    dims.style.setProperty("--dim-h", `${height}px`);
  }

  /** The width a fixed box spans, where a scrollbar takes a part of the window. */
  function measure() {
    const bar = root.innerWidth - html.clientWidth;
    if (bar > 0) html.style.setProperty("--view-w", `${html.clientWidth}px`);
    else html.style.removeProperty("--view-w");
    place();
  }

  function forget() {
    root.clearTimeout(late);
    keptScroll = null;
  }

  function opened() {
    if (phone.matches && keptScroll === null) keptScroll = root.scrollY;
    root.clearTimeout(late);
    place();
  }

  function putBack() {
    if (keptScroll !== null && !isOpen() && Math.abs(root.scrollY - keptScroll) > 1) root.scrollTo({ top: keptScroll, behavior: "instant" });
  }

  function closed() {
    if (keptScroll === null) return;
    putBack();
    root.clearTimeout(late);
    late = root.setTimeout(() => { putBack(); if (!isOpen()) forget(); }, KEYBOARD_LEAVES_MS);
  }

  root.phoneWindows = { opened, closed };

  measure();
  root.addEventListener("scroll", place, { passive: true });
  root.addEventListener("resize", measure);
  // A finger that scrolls on right after closing goes on from where it is.
  doc.addEventListener("touchstart", () => { if (!isOpen()) forget(); }, { passive: true });
})(typeof window !== "undefined" ? window : globalThis);
