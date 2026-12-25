/* Motion of the phone header (DESIGN_SYSTEM.md §7 and §7-1).
   - While its search has the keyboard, the page holds still and only the results list scrolls, so the header has
     nothing to follow; the header is set once onto the visible part of the screen when the keyboard moves it (with
     the iOS keyboard up, fixed boxes stay on the page's frame while the visible area can sit lower).
   - The brand capsule folds into its logo circle while the page scrolls down and opens again when the page scrolls
     back up or returns to the top. Only a class on <html> changes here; the fold itself is CSS (clip-path and
     opacity) and stays off on desktop.
   - The header shapes turn into the next page's shapes when the page changes (CSS view transitions). On a weak
     phone the new page's own start-up work leaves the morph without frames, so there the outgoing page skips it
     and the page changes as it did before. Once a transition ends, the bottom bar's box is set afresh for one
     frame: iOS Safari could otherwise keep the bar where the page was during the transition, halfway up the screen. */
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
  var RESEAT_CLASS = 'dock-reseat';
  // A page transition lasts well under a second; past this the bar is set afresh anyway.
  var TRANSITION_WAIT_MS = 3000;
  // The page morph needs a fast phone: measured with the processor 3 times slower it already drops frames while
  // the new page starts up. Chromium reports memory rounded down to a power of two (a 6 GB phone reports 4), and
  // only its top tier reports 8.
  var MORPH_MEMORY_GB = 8;
  // The open search results sit 8 under the field and keep 16 of air above the keyboard; never shorter than two
  // results.
  var RESULTS_GAP = 8;
  var RESULTS_AIR = 16;
  var MIN_RESULTS = 96;
  var PINNED_CLASS = 'is-search-pinned';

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

  /**
   * Where the header and its open search results go while the visible area has moved away from the top of the
   * page's frame (iOS with the keyboard up: fixed boxes stay on the frame, the reader scrolls the visible part).
   * ``fieldBottom`` is the field's bottom edge in the frame, before any shift. Pure, so it can be tested without
   * a DOM: ``shift`` moves the header down to the visible top, ``resultsMax`` is the room left under the field.
   */
  function searchPin(viewport, fieldBottom) {
    var top = Math.max(0, Number(viewport && viewport.offsetTop) || 0);
    var height = Math.max(0, Number(viewport && viewport.height) || 0);
    var room = height - (Number(fieldBottom) || 0) - RESULTS_GAP - RESULTS_AIR;
    return { shift: Math.round(top), resultsMax: Math.max(MIN_RESULTS, Math.floor(room)) };
  }

  /**
   * Whether a touch that moves should be kept from scrolling the page: while the header search has the keyboard,
   * only its results list scrolls, and only when it has more than it shows. Following the page's scroll from script
   * always lags a frame behind on iOS (the header shook, then settled), so the page simply holds still. Pure.
   */
  function holdsPageScroll(state) {
    if (!state || !state.searching) return false;
    return !(state.inResults && state.resultsScroll);
  }

  /** Whether to keep waiting for a page transition to end before setting the bottom bar afresh. Pure. */
  function waitsForTransition(isActive, elapsedMs) {
    return Boolean(isActive) && elapsedMs < TRANSITION_WAIT_MS;
  }

  var api = {
    nextFoldState: nextFoldState,
    isWeakDevice: isWeakDevice,
    holdsPageScroll: holdsPageScroll,
    waitsForTransition: waitsForTransition,
    searchPin: searchPin,
    TOP_ZONE: TOP_ZONE,
    FOLD_AFTER: FOLD_AFTER,
    OPEN_AFTER: OPEN_AFTER,
    TRANSITION_WAIT_MS: TRANSITION_WAIT_MS,
  };
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
    return;
  }

  root.panelMotion = { isWeakDevice: isWeakDevice };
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
  // A page restored from the back-forward cache comes back with its live glass, and its bar set afresh.
  root.addEventListener('pageshow', function (event) {
    document.documentElement.classList.remove(SWAP_CLASS);
    if (event.persisted) reseatDock();
  });

  /** For one frame the bar's box drops its own layer (panel-nav-modes.css), so it is placed on the screen afresh. */
  function reseatDock() {
    var dock = document.querySelector('.bottom-dock');
    if (!dock) return;
    var html = document.documentElement;
    html.classList.add(RESEAT_CLASS);
    void dock.offsetHeight;
    root.requestAnimationFrame(function () {
      html.classList.remove(RESEAT_CLASS);
    });
  }

  function isTransitionActive() {
    try {
      return document.documentElement.matches(':active-view-transition');
    } catch (err) {
      // An engine without the selector runs no page transitions (the CSS is gated on it).
      return false;
    }
  }

  /** Sets the bar afresh once the page transition that showed this page, if any, has ended. */
  function initDockReseat() {
    if (!document.querySelector('.bottom-dock')) return;
    var started = root.performance.now();
    function check() {
      if (waitsForTransition(isTransitionActive(), root.performance.now() - started)) {
        root.requestAnimationFrame(check);
        return;
      }
      reseatDock();
    }
    check();
  }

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

  /** While the header search is open, keep the header on the visible area instead of the page's frame. */
  function initSearchPin() {
    var viewport = root.visualViewport;
    var header = document.querySelector('.topbar');
    var field = header && header.querySelector('.topbar-search');
    var input = field && field.querySelector('[data-panel-search-input]');
    if (!viewport || !field || !input) return;
    var pending = false;

    function isOpen() {
      return field.contains(document.activeElement) || input.value !== '';
    }

    function apply() {
      pending = false;
      if (!isOpen()) {
        header.classList.remove(PINNED_CLASS);
        header.style.removeProperty('--hdr-pin');
        header.style.removeProperty('--hdr-results-max');
        return;
      }
      // The field's bottom without the current shift: once pinned, that is where it sits in the visible area.
      var shift = parseFloat(header.style.getPropertyValue('--hdr-pin')) || 0;
      var pin = searchPin(viewport, field.getBoundingClientRect().bottom - shift);
      header.style.setProperty('--hdr-pin', pin.shift + 'px');
      header.style.setProperty('--hdr-results-max', pin.resultsMax + 'px');
      header.classList.add(PINNED_CLASS);
    }

    function schedule() {
      if (pending) return;
      pending = true;
      root.requestAnimationFrame(apply);
    }

    viewport.addEventListener('scroll', schedule);
    viewport.addEventListener('resize', schedule);
    field.addEventListener('focusin', schedule);
    field.addEventListener('focusout', schedule);
    input.addEventListener('input', schedule);

    var results = field.querySelector('[data-panel-search-results]');
    // Only while the search has the keyboard: a listener that may stop a scroll makes every touch on the page wait
    // for the script first.
    var hold = function (event) {
      var inResults = Boolean(results && results.contains(event.target));
      var state = {
        searching: field.contains(document.activeElement),
        inResults: inResults,
        resultsScroll: inResults && results.scrollHeight > results.clientHeight,
      };
      if (event.cancelable && holdsPageScroll(state)) event.preventDefault();
    };
    field.addEventListener('focusin', function () { document.addEventListener('touchmove', hold, { passive: false }); });
    field.addEventListener('focusout', function () { document.removeEventListener('touchmove', hold); });
  }

  function init() {
    initFold();
    initSearchPin();
    initDockReseat();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})(typeof window !== 'undefined' ? window : this);
