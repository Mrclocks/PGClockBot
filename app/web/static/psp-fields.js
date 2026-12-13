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
    ["variza", "واریزا (Variza)"],
    ["mock", "Mock (فقط تست محلی)"],
  ];

  // Field -> providers that use it. Fields not listed (name, provider, enabled) are shared.
  const FIELD_PROVIDERS = {
    merchant: ["zarinpal"],
    api_key: ["sunpay", "tonpays", "tetraminator", "blupal", "variza"],
    sandbox: ["zarinpal"],
    pay_url: ["sunpay"],
    request_method: ["sunpay"],
    blupal_url: ["blupal"],
    variza_url: ["variza"],
    webhook_secret: ["tonpays", "variza"],
    note_tetraminator: ["tetraminator"],
    note_blupal: ["blupal"],
    note_variza: ["variza"],
  };

  // One muted line under the API key: a rule the provider enforces only when a customer pays.
  // \u2066…\u2069 keeps a Latin key prefix left-to-right inside the Persian sentence.
  const NOTES = {
    note_tetraminator: "به آدرس عمومی HTTPS پنل نیاز دارد. مبلغ فاکتور به تومان فرستاده می‌شود.",
    note_variza: "توکن API و رمز وب‌هوک (\u2066Webhook Secret\u2069) را از پنل واریزا بردارید؛ بدون رمز وب‌هوک لینک پرداخت ساخته نمی‌شود. به آدرس عمومی HTTPS پنل نیاز دارد.",
    note_blupal: "فقط کلید واقعی بلوپال پذیرفته می‌شود که با \u2066blu_live_\u2069 شروع می‌شود. مبلغ هر پرداخت باید بین ۱۰٬۰۰۰ و ۵۰٬۰۰۰٬۰۰۰ تومان باشد.",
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

  const api = { PROVIDERS, FIELD_PROVIDERS, NOTES, knownProvider, isShown, providerSelectId, showWhenAttrs };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.PspFields = api;
})(typeof window !== "undefined" ? window : globalThis);
