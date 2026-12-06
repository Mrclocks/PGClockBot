/* «تبدیل تومان به هر ارز» in the crypto payment settings: one row per wallet asset.
   The rows have no field names; this keeps the form's hidden JSON (s_crypto_asset_rates) in step
   with them. Rules of assets that have no row (a removed wallet's) stay as they were saved, so
   re-adding that wallet brings its rule back. The server checks every value again. */
(function (root) {
  "use strict";

  /** The rules to save: the saved ones, with each row's asset replaced by what the row shows now. */
  function mergeRules(savedJson, rows) {
    let rules;
    try {
      rules = JSON.parse(savedJson || "{}");
    } catch (_) {
      rules = {};
    }
    if (!rules || typeof rules !== "object" || Array.isArray(rules)) rules = {};
    rows.forEach((row) => {
      const asset = String(row.asset || "");
      if (!asset) return;
      const rule = {};
      Object.keys(row.values || {}).forEach((field) => {
        const value = String(row.values[field] == null ? "" : row.values[field]).trim();
        if (value) rule[field] = value;
      });
      rules[asset] = rule;
    });
    return JSON.stringify(rules);
  }

  const MODE_BADGES = {
    off: { className: "badge neutral", text: "خاموش" },
    manual: { className: "badge ok", text: "نرخ دستی" },
    api: { className: "badge ok", text: "نرخ از API" },
  };

  /** The badge for a mode chosen but not saved yet; null while the saved mode is chosen (the page's badge holds). */
  function pendingBadge(savedMode, chosenMode) {
    if (chosenMode === savedMode) return null;
    return MODE_BADGES[chosenMode] || null;
  }

  /** The badge and status line describe the saved rule; after a mode change they show the choice instead. */
  function showChosenMode(row) {
    const select = row.querySelector('[data-field="mode"]');
    const badge = row.querySelector("[data-crypto-rate-badge]");
    if (!select || !badge) return;
    if (!("savedText" in badge.dataset)) {
      badge.dataset.savedText = badge.textContent;
      badge.dataset.savedClass = badge.className;
      badge.dataset.savedTone = badge.getAttribute("data-tone") || "";
    }
    const pending = pendingBadge(row.getAttribute("data-saved-mode"), select.value);
    badge.textContent = pending ? pending.text : badge.dataset.savedText;
    badge.className = pending ? pending.className : badge.dataset.savedClass;
    const tone = pending ? "" : badge.dataset.savedTone;
    if (tone) badge.setAttribute("data-tone", tone);
    else badge.removeAttribute("data-tone");
    row.querySelectorAll("[data-crypto-rate-status]").forEach((line) => {
      line.hidden = Boolean(pending);
    });
  }

  function readRow(row) {
    const values = {};
    row.querySelectorAll("[data-field]").forEach((el) => {
      values[el.getAttribute("data-field")] = el.value;
    });
    return { asset: row.getAttribute("data-asset"), values };
  }

  function sync(editor) {
    const hidden = editor.querySelector("[data-crypto-rates-json]");
    if (!hidden) return;
    const rowEls = Array.from(editor.querySelectorAll("[data-crypto-rate-row]"));
    rowEls.forEach(showChosenMode);
    hidden.value = mergeRules(hidden.value, rowEls.map(readRow));
  }

  function bind(doc) {
    doc.querySelectorAll("[data-crypto-rates]").forEach((editor) => {
      const update = () => sync(editor);
      editor.addEventListener("input", update);
      // The segmented mode buttons (panel-ds.js) fire input and change on their hidden select.
      editor.addEventListener("change", update);
      const form = editor.closest("form");
      if (form) form.addEventListener("submit", update);
    });
  }

  const api = { mergeRules, pendingBadge, sync, bind };
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.CryptoRates = api;
    if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", () => bind(root.document));
    else bind(root.document);
  }
})(typeof window !== "undefined" ? window : globalThis);
