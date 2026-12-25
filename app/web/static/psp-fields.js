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
    ["aqayepardakht", "آقای پرداخت"],
    ["abangateway", "آبان گیت وی (AbanGateway)"],
    ["nowpayments", "ناوپیمنتس (NOWPayments، ارز دیجیتال)"],
    ["cubepay", "کیوب‌پی (CubePay)"],
    ["variza", "واریزا (Variza)"],
    ["atlaspay", "اطلس‌پی (AtlasPay)"],
    ["mock", "Mock (فقط تست محلی)"],
  ];

  // Field -> providers that use it. Fields not listed (name, provider, enabled) are shared.
  const FIELD_PROVIDERS = {
    merchant: ["zarinpal"],
    api_key: ["sunpay", "tonpays", "tetraminator", "blupal", "aqayepardakht", "abangateway", "nowpayments", "cubepay", "variza", "atlaspay"],
    sandbox: ["zarinpal", "aqayepardakht"],
    pay_url: ["sunpay"],
    request_method: ["sunpay"],
    blupal_url: ["blupal"],
    variza_url: ["variza"],
    webhook_secret: ["tonpays", "abangateway", "nowpayments", "variza"],
    note_tetraminator: ["tetraminator"],
    note_blupal: ["blupal"],
    note_aqayepardakht: ["aqayepardakht"],
    note_abangateway: ["abangateway"],
    note_nowpayments: ["nowpayments"],
    note_cubepay: ["cubepay"],
    note_variza: ["variza"],
  };

  // One muted line under the API key: a rule the provider enforces only when a customer pays.
  // \u2066…\u2069 keeps a Latin key prefix left-to-right inside the Persian sentence.
  const NOTES = {
    note_tetraminator: "پنل باید HTTPS داشته باشد. مبلغ به تومان است.",
    note_aqayepardakht: "پین را از پنل آقای پرداخت بگیرید. حالت آزمایشی پول واقعی نمی‌گیرد ولی سفارش را تأیید می‌کند؛ بعد از تست خاموشش کنید.",
    note_abangateway: "کلید API (\u2066ag_live_\u2069 یا \u2066ag_test_\u2069) و کلید امضای وب‌هوک را از آبان گیت وی بگیرید. پنل باید HTTPS داشته باشد.",
    note_nowpayments: "کلید API و \u2066IPN Secret\u2069 را از NOWPayments بگیرید؛ دومی «رمز وب‌هوک» است. مبلغ با نرخ تتر (\u2066USDT\u2069) به دلار می‌شود. پنل باید HTTPS داشته باشد.",
    note_cubepay: "توکن را از ربات فروشندهٔ کیوب‌پی بگیرید. پنل باید HTTPS داشته باشد. مبلغ به ریال است.",
    note_variza: "توکن API و رمز وب‌هوک (\u2066Webhook Secret\u2069) را از واریزا بگیرید؛ هر دو لازم است. پنل باید HTTPS داشته باشد.",
    note_blupal: "کلید باید با \u2066blu_live_\u2069 شروع شود. هر پرداخت از ۱۰٬۰۰۰ تا ۵۰٬۰۰۰٬۰۰۰ تومان.",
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
