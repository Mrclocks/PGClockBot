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
    const rows = Array.from(editor.querySelectorAll("[data-crypto-rate-row]")).map(readRow);
    hidden.value = mergeRules(hidden.value, rows);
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

  const api = { mergeRules, sync, bind };
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.CryptoRates = api;
    if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", () => bind(root.document));
    else bind(root.document);
  }
})(typeof window !== "undefined" ? window : globalThis);
