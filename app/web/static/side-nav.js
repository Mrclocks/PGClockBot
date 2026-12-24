/* The sidebar's areas: the small button beside an area shows or hides its pages in place, without leaving the page.
   The open area comes open from the server; the button is a real <button>, so Enter and Space work by themselves. */
(function (root) {
  'use strict';

  /** Flip the list a toggle controls; returns whether it is open now. */
  function toggle(button, doc) {
    var pages = doc.getElementById(button.getAttribute('aria-controls'));
    if (!pages) return false;
    var open = button.getAttribute('aria-expanded') !== 'true';
    button.setAttribute('aria-expanded', open ? 'true' : 'false');
    pages.hidden = !open;
    return open;
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { toggle: toggle };
    return;
  }

  var nav = document.querySelector('[data-side-nav]');
  if (!nav) return;
  nav.addEventListener('click', function (e) {
    var button = e.target.closest('[data-area-toggle]');
    if (button) toggle(button, document);
  });
})(typeof window !== 'undefined' ? window : this);
