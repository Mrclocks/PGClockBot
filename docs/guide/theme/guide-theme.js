/* Light or dark before the first paint: the choice made in the web panel (same browser), else the system's. */
(function () {
  'use strict';
  var saved = null;
  try { saved = localStorage.getItem('panel-theme'); } catch (err) { /* private mode */ }
  if (saved === 'light' || saved === 'dark') document.documentElement.setAttribute('data-theme', saved);
})();
