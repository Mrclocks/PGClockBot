/* Where an open menu goes (DESIGN_SYSTEM.md, «منوی بازشو»): one rule for lists, «⋯» menus and the calendar.
   It opens 8 under its button, on the button's opening side and flush with its edge. When it does not fit there it opens above; when it fits on neither side it takes the
   roomier one and scrolls inside. It never leaves the visible part of the screen. */
(function (root) {
  'use strict';

  var GAP = 8;
  var PAD = 8;
  // A menu on a very short screen still shows two rows.
  var MIN_HEIGHT = 96;
  // A button that moved further than this under an open menu means the reader is scrolling, not a leftover pixel.
  var MOVED = 6;

  /**
   * Pure. ``anchor`` {left, right, top, bottom}, ``size`` {width, height}, ``view`` {left, top, right, bottom} (the
   * visible part), all in the same coordinates. The menu shares the left edge of its button, where the opening mark is
   * in a right-to-left page; the right edge only when it would leave the screen. ``limit`` is the tallest it may be.
   */
  function menuBox(anchor, size, view, options) {
    var limit = (options && options.limit) || Infinity;
    var width = Math.min(size.width, view.right - view.left - 2 * PAD);
    var wanted = Math.min(size.height, limit);
    var below = view.bottom - anchor.bottom - GAP - PAD;
    var above = anchor.top - view.top - GAP - PAD;
    var up = below < wanted && above > below;
    var height = Math.min(wanted, Math.max(MIN_HEIGHT, up ? above : below));
    var fromRight = anchor.right - width;
    var fits = function (left) { return left >= view.left + PAD && left + width <= view.right - PAD; };
    var atRight = !fits(anchor.left) && fits(fromRight);
    var left = atRight ? fromRight : anchor.left;
    left = Math.max(view.left + PAD, Math.min(left, view.right - PAD - width));
    var top = up ? anchor.top - GAP - height : anchor.bottom + GAP;
    top = Math.max(view.top + PAD, Math.min(top, view.bottom - PAD - height));
    return { left: Math.round(left), top: Math.round(top), width: width, height: height, up: up, atRight: atRight, scrolls: height < size.height };
  }

  function hasMoved(from, to) {
    return Math.abs(from.top - to.top) > MOVED || Math.abs(from.left - to.left) > MOVED;
  }

  /** The visible part in the coordinates of getBoundingClientRect, and the fixed frame's own origin there. With the
      iOS keyboard up the two differ, and browsers disagree which of them the rects count from: so it is measured. */
  function visibleView(menu) {
    var vv = root.visualViewport;
    var width = (vv && vv.width) || root.innerWidth;
    var height = (vv && vv.height) || root.innerHeight;
    var shiftX = (vv && vv.offsetLeft) || 0;
    var shiftY = (vv && vv.offsetTop) || 0;
    var origin = { x: 0, y: 0 };
    if (shiftX || shiftY) {
      var animation = menu.style.animation;
      menu.style.setProperty('animation', 'none', 'important');
      menu.style.setProperty('left', '0px', 'important');
      menu.style.setProperty('top', '0px', 'important');
      var at = menu.getBoundingClientRect();
      origin = { x: at.left, y: at.top };
      menu.style.animation = animation;
    }
    var left = origin.x + shiftX;
    var top = origin.y + shiftY;
    return { left: left, top: top, right: left + width, bottom: top + height, origin: origin };
  }

  /** Places an open, fixed ``menu`` (already as wide as it wants to be) at ``anchor``. */
  function place(menu, anchor, options) {
    var set = function (name, value) { menu.style.setProperty(name, value, 'important'); };
    var scrolled = menu.scrollTop;
    set('max-height', 'none');
    var view = visibleView(menu);
    var box = menuBox(anchor.getBoundingClientRect(), { width: menu.offsetWidth, height: menu.offsetHeight }, view, options);
    set('left', box.left - view.origin.x + 'px');
    set('top', box.top - view.origin.y + 'px');
    set('right', 'auto');
    set('bottom', 'auto');
    if (box.scrolls) {
      set('max-height', box.height + 'px');
      set('overflow-y', 'auto');
      menu.scrollTop = scrolled;
    }
    // The opening motion grows from the button's side (CSS).
    menu.toggleAttribute('data-drop-up', box.up);
    menu.toggleAttribute('data-from-right', box.atRight);
    return box;
  }

  var api = { menuBox: menuBox, hasMoved: hasMoved, place: place };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.panelMenus = api;
})(typeof window === 'undefined' ? this : window);
