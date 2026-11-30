/* Motion of the phone header (DESIGN_SYSTEM.md §7 and §7-1).
   - The brand capsule folds into its logo circle while the page scrolls down and opens again when the page scrolls
     back up or returns to the top. Only a class on <html> changes here; the fold itself is CSS (clip-path and
     opacity) and stays off on desktop.
   - The header shapes turn into the next page's shapes when the page changes (CSS view transitions). On a weak
     phone the new page's own start-up work leaves the morph without frames, so there the outgoing page skips it
     and the page changes as it did before. */
(function (root) {
  'use strict';

  // Above this the page counts as "at the top": the capsule is always open there.
  var TOP_ZONE = 24;
  // A scroll down this far past the last turning point folds the capsule; a jitter of a few pixels does not.
  var FOLD_AFTER = 8;
  // Scrolling back up this far opens it again, without the reader having to go all the way to the top.
  var OPEN_AFTER = 32;
  var FOLDED_CLASS = 'hdr-folded';
  var SWAP_CLASS = 'hdr-swapping';
  // The page morph needs a fast phone: measured with the processor 3 times slower it already drops frames while
  // the new page starts up. Chromium reports memory rounded down to a power of two (a 6 GB phone reports 4), and
  // only its top tier reports 8.
  var MORPH_MEMORY_GB = 8;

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

  /**
   * True when the browser says the device is too weak for the page morph. Only browsers that report memory
   * (Chromium) are judged: Safari does not report it, and every iPhone that runs these transitions is fast.
   */
  function isWeakDevice(nav) {
    var memory = nav && Number(nav.deviceMemory);
    return Boolean(memory) && memory < MORPH_MEMORY_GB;
  }

  var api = {
    nextFoldState: nextFoldState,
    isWeakDevice: isWeakDevice,
    TOP_ZONE: TOP_ZONE,
    FOLD_AFTER: FOLD_AFTER,
    OPEN_AFTER: OPEN_AFTER,
  };
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
    return;
  }

  var weak = isWeakDevice(root.navigator);
  root.addEventListener('pageswap', function (event) {
    if (!event.viewTransition) return;
    if (weak) {
      event.viewTransition.skipTransition();
      return;
    }
    // The outgoing page is pictured right after this event, before its :active-view-transition styles apply:
    // this class gives its shapes the transition glass in time for the picture (panel-nav-modes.css).
    document.documentElement.classList.add(SWAP_CLASS);
  });
  // A page restored from the back-forward cache comes back with its live glass.
  root.addEventListener('pageshow', function () {
    document.documentElement.classList.remove(SWAP_CLASS);
  });

  function initFold() {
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

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initFold);
  else initFold();
})(typeof window !== 'undefined' ? window : this);
