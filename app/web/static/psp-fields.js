/* Online (API) gateway rows in the payment settings: which fields each provider uses.
   A row shows only the fields of its chosen provider. The others are hidden, not removed,
   through the design system's dependent-field rule (data-ds-show-when), so switching the
   provider back keeps what was typed. The server reads only the fields of the saved provider. */
(function (root) {
  "use strict";

  const PROVIDERS = [
    ["zarinpal", "زرین‌پال"],
    ["sunpay", "سان‌پی (SunPay)"],
    ["tonpays", "تون‌پیز (TonPays)"],
    ["tetraminator", "تترامیناتور (Tetraminator)"],
    ["blupal", "بلوپال (BluPal)"],
    ["atlaspay", "اطلس‌پی (AtlasPay)"],
    ["mock", "Mock (فقط تست محلی)"],
  ];

  // Field -> providers that use it. Fields not listed (name, provider, enabled) are shared.
  const FIELD_PROVIDERS = {
    merchant: ["zarinpal"],
    api_key: ["sunpay", "tonpays", "tetraminator", "blupal", "atlaspay"],
    sandbox: ["zarinpal"],
    pay_url: ["sunpay"],
    request_method: ["sunpay"],
    blupal_url: ["blupal"],
    webhook_secret: ["tonpays"],
  };

  function knownProvider(provider) {
    return PROVIDERS.some((pair) => pair[0] === provider) ? provider : PROVIDERS[0][0];
  }

  /** Whether a row with this provider shows the field. Shared fields are always shown. */
  function isShown(field, provider) {
    const owners = FIELD_PROVIDERS[field];
    return !owners || owners.indexOf(knownProvider(provider)) >= 0;
  }

  /** The id of a row's provider select: row ids come from storage, so keep only selector-safe characters. */
  function providerSelectId(rowId) {
    return "psp-provider-" + String(rowId || "").replace(/[^A-Za-z0-9_-]/g, "-");
  }

  /** Attributes that make an element follow the row's provider: the show-when rule and its current state. */
  function showWhenAttrs(field, rowId, provider) {
    const owners = FIELD_PROVIDERS[field];
    if (!owners) return "";
    return ' data-ds-show-when="#' + providerSelectId(rowId) + ":" + owners.join(",") + '"' +
      (isShown(field, provider) ? "" : " hidden");
  }

  const api = { PROVIDERS, FIELD_PROVIDERS, knownProvider, isShown, providerSelectId, showWhenAttrs };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.PspFields = api;
})(typeof window !== "undefined" ? window : globalThis);
