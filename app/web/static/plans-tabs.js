/* The plans page shows one kind at a time (?tab=resellers, categories, packs; user plans without it). This tells the
   add-plan button what a new plan starts as, and takes a redirect to the kind it is about. */
(function (root) {
  'use strict';

  var RESELLER_HASH_KINDS = {
    '#reseller-plans': 'fixed',
    '#reseller-plans-fixed': 'fixed',
    '#reseller-plans-payg': 'payg',
    '#reseller-plans-addons': 'addon_volume'
  };

  /* Audience and kind the add-plan form opens with: the reseller tab (or a redirect anchor inside it) starts a
     reseller plan, the packs tab a volume pack, everything else a user plan. Only a platform admin can add reseller
     plans. */
  function addPlanDefaults(isPlatformAdmin, activeTab, hash) {
    if (activeTab === 'packs') return { audience: 'users', kind: 'addon_volume' };
    if (!isPlatformAdmin) return { audience: 'users', kind: 'fixed' };
    if (Object.prototype.hasOwnProperty.call(RESELLER_HASH_KINDS, hash || '')) {
      return { audience: 'resellers', kind: RESELLER_HASH_KINDS[hash] };
    }
    return { audience: activeTab === 'resellers' ? 'resellers' : 'users', kind: 'fixed' };
  }

  function activeTab(doc) {
    var open = doc.querySelector('[data-plans-panel]:not([hidden])');
    return open ? open.getAttribute('data-plans-panel') : 'users';
  }

  var api = { addPlanDefaults: addPlanDefaults, activeTab: activeTab };
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
    return;
  }
  root.PlansTabs = api;

  // Redirects after a save point at an anchor of another kind (#reseller-plans, #user-service-addons): open the page
  // of that kind, with the message the redirect carries, so the title and «+ …» match the list.
  var doc = root.document;
  var target = root.location.hash ? doc.getElementById(root.location.hash.slice(1)) : null;
  var panel = target && target.closest('[data-plans-panel]');
  if (!panel || !panel.hidden) return;
  var url = new URL(root.location.href);
  url.searchParams.delete('categories');
  url.searchParams.set('tab', panel.getAttribute('data-plans-panel'));
  root.location.replace(url.pathname + url.search + url.hash);
})(typeof window !== 'undefined' ? window : globalThis);
