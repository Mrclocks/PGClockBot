/* The offer to install the panel as an app (_install_hint.html, DESIGN_SYSTEM.md §7-7). It shows only where installing
   works, never inside the installed app, and stays away for 30 days once it was closed. A browser that can install by
   itself gets its own window with one tap; the others get the steps for this device. */
(function (root) {
  'use strict';

  var KEY = 'panel-install-hint';
  var QUIET_MS = 30 * 24 * 60 * 60 * 1000;

  /** Which steps fit this browser; '' where the panel cannot be installed (Firefox on a computer, for one). */
  function platformOf(nav) {
    var agent = String(nav.userAgent || '');
    if (/iPad|iPhone|iPod/.test(agent) || (nav.platform === 'MacIntel' && nav.maxTouchPoints > 1)) return 'ios';
    if (/Android/.test(agent)) return 'android';
    if (/Chrome\/|Chromium\//.test(agent)) return 'desktop';
    var safari = /Version\/(\d+)[.\d]* Safari\//.exec(agent);
    return safari && Number(safari[1]) >= 17 && /Macintosh/.test(agent) ? 'mac' : '';
  }

  function shouldShow(state) {
    if (state.isInstalled || !state.platform) return false;
    var closedAt = Number(state.closedAt) || 0;
    return !closedAt || closedAt > state.now || state.now - closedAt >= QUIET_MS;
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { platformOf: platformOf, shouldShow: shouldShow, QUIET_MS: QUIET_MS };
    return;
  }

  var doc = root.document;
  var platform = platformOf(root.navigator);
  var browserPrompt = null;

  function stored() {
    try { return root.localStorage.getItem(KEY); } catch (error) { return null; }
  }

  function close() {
    doc.documentElement.classList.remove('can-install');
    try { root.localStorage.setItem(KEY, String(Date.now())); } catch (error) { /* storage is off: the offer comes back on the next visit */ }
  }

  function isInstalled() {
    return root.navigator.standalone === true || root.matchMedia('(display-mode: standalone)').matches;
  }

  function openSteps() {
    doc.querySelectorAll('[data-install-steps]').forEach(function (list) {
      list.hidden = list.getAttribute('data-install-steps') !== platform;
    });
    root.openModal('modal-install');
  }

  function install() {
    if (!browserPrompt) return openSteps();
    var asked = browserPrompt;
    browserPrompt = null;
    asked.prompt();
    asked.userChoice.then(function (choice) { if (choice.outcome === 'accepted') close(); });
  }

  if (shouldShow({ isInstalled: isInstalled(), platform: platform, closedAt: stored(), now: Date.now() })) {
    // A class on the page itself: the home page draws its body again, and the row must stay as it was.
    doc.documentElement.classList.add('can-install');
  }
  root.addEventListener('beforeinstallprompt', function (event) {
    event.preventDefault();
    browserPrompt = event;
  });
  root.addEventListener('appinstalled', close);
  doc.addEventListener('click', function (event) {
    if (event.target.closest('[data-install-open]')) install();
    else if (event.target.closest('[data-install-close]')) close();
  });
})(typeof window !== 'undefined' ? window : globalThis);
