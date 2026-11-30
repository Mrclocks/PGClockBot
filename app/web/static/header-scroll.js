/* The phone header's brand capsule folds into its logo circle while the page scrolls down and opens again when
   the page scrolls back up or returns to the top (DESIGN_SYSTEM.md §7). Only a class on <html> changes here; the
   fold itself is CSS (clip-path and opacity), so it runs on the compositor and stays off on desktop. */
(function (root) {
  'use strict';

  // Above this the page counts as "at the top": the capsule is always open there.
  var TOP_ZONE = 24;
  // A scroll down this far past the last turning point folds the capsule; a jitter of a few pixels does not.
  var FOLD_AFTER = 8;
  // Scrolling back up this far opens it again, without the reader having to go all the way to the top.
  var OPEN_AFTER = 32;
  var FOLDED_CLASS = 'hdr-folded';

  /**
   * Next fold state for a new scroll position. ``anchor`` is the turning point the distances count from: the
   * deepest point while folded, the highest point while open. Pure, so it can be tested without a DOM.
   */
  function nextFoldState(state, scrollY) {
    var y = Math.max(0, Number(scrollY) || 0);
    if (y <= TOP_ZONE) return { folded: false, anchor: y };
    if (state.folded) {
      if (y > state.anchor) return { folded: true, anchor: y };
      return state.anchor - y >= OPEN_AFTER ? { folded: false, anchor: y } : state;
    }
    if (y < state.anchor) return { folded: false, anchor: y };
    return y - state.anchor >= FOLD_AFTER ? { folded: true, anchor: y } : state;
  }

  var api = { nextFoldState: nextFoldState, TOP_ZONE: TOP_ZONE, FOLD_AFTER: FOLD_AFTER, OPEN_AFTER: OPEN_AFTER };
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
    return;
  }

  function init() {
    // A page without the header brand (the login page) has nothing to fold; CSS limits the fold to phones.
    if (!document.querySelector('.topbar-brand')) return;
    var html = document.documentElement;
    var state = { folded: false, anchor: 0 };
    var pending = false;

    function apply() {
      pending = false;
      var next = nextFoldState(state, root.scrollY);
      if (next.folded !== state.folded) html.classList.toggle(FOLDED_CLASS, next.folded);
      state = next;
    }

    root.addEventListener('scroll', function () {
      if (pending) return;
      pending = true;
      root.requestAnimationFrame(apply);
    }, { passive: true });
    apply();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})(typeof window !== 'undefined' ? window : this);
