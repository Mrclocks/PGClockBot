/* Mini App core: Telegram WebApp bridge, API client, escaping and formatting. */
(function (root) {
  "use strict";

  const settings = { currency: "تومان" };

  /** The Telegram WebApp object, read live: the SDK loads async and may arrive late or never. */
  function webApp() {
    return (root.Telegram && root.Telegram.WebApp) || null;
  }

  function launch() {
    return root.PGMiniLaunch || null;
  }

  // Read before the page rewrites the address (launch.js does the same even earlier).
  const hashInitData = (() => {
    const l = launch();
    if (l && l.initData) return l.initData;
    const raw = String((root.location && root.location.hash) || "").replace(/^#/, "");
    const at = raw.indexOf("tgWebAppData=");
    if (at < 0) return "";
    try {
      return new URLSearchParams(raw.slice(at)).get("tgWebAppData") || "";
    } catch (_) {
      return "";
    }
  })();

  // "pending" until the SDK script loads or fails; without launch.js its fate is unknown.
  let sdkState = launch() ? "pending" : (webApp() ? "ready" : "unknown");
  if (launch()) {
    Promise.resolve(launch().sdk).then((ok) => { sdkState = ok ? "ready" : "failed"; }, () => { sdkState = "failed"; });
  }

  function sdkPending() {
    return sdkState === "pending";
  }

  function sdkFailed() {
    return sdkState === "failed" && !webApp();
  }

  /** Resolves when the SDK has loaded or failed, or after ``ms``, whichever is first. */
  function whenTelegram(ms) {
    const l = launch();
    if (!l || !sdkPending()) return Promise.resolve(!!webApp());
    return Promise.race([
      Promise.resolve(l.sdk).then((ok) => !!ok, () => false),
      new Promise((resolve) => root.setTimeout(() => resolve(!!webApp()), ms)),
    ]);
  }

  /**
   * True when the page was opened in a browser, not by Telegram: no sign-in, no Telegram launch
   * parameters, and the SDK (if it loaded at all) reports no Telegram platform.
   */
  function outsideTelegram() {
    if (getInitData()) return false;
    const l = launch();
    if (l && l.inTelegram) return false;
    const w = webApp();
    return !w || !w.platform || w.platform === "unknown";
  }

  const BOT_USERNAME = /^[A-Za-z][A-Za-z0-9_]{3,31}$/;

  /** This Mini App's bot, from the page (public), or "" when the server did not say. */
  function botUsername() {
    const doc = root.document;
    const meta = doc && typeof doc.querySelector === "function" ? doc.querySelector('meta[name="pg-mini-bot"]') : null;
    const value = meta && typeof meta.getAttribute === "function" ? String(meta.getAttribute("content") || "") : "";
    return BOT_USERNAME.test(value) ? value : "";
  }

  /** The SDK's initData, else the one Telegram put in the address. */
  function getInitData() {
    const w = webApp();
    return (w && w.initData) || hashInitData;
  }

  // A shop's Mini App lives at /miniapp/s/<key>/; the key names the shop, and the server
  // still verifies every request with that shop bot's own signature.
  const SHOP_PATH = /^\/miniapp\/s\/([A-Za-z0-9_-]{16,32})\/?$/;

  /** The shop key from this page's address, or "" for the platform Mini App. */
  function shopKey() {
    const match = SHOP_PATH.exec((root.location && root.location.pathname) || "");
    return match ? match[1] : "";
  }

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
    );
  }

  /** Only absolute http(s) links may be opened; everything else is dropped. */
  function safeUrl(value) {
    const s = String(value || "").trim();
    return /^https?:\/\/[^\s]+$/i.test(s) ? s : "";
  }

  /** Same-origin relative panel path, never protocol-relative or absolute. */
  function safePanelPath(path) {
    const p = String(path || "");
    if (!p.startsWith("/") || p.startsWith("//") || p.includes("://") || p.includes("\\")) return "";
    return p;
  }

  function num(value) {
    return (Number(value) || 0).toLocaleString("fa-IR");
  }

  /** An amount as the web panel shows it: Persian digits, «٬» between thousands, then the currency. */
  function money(value) {
    // A no-break space: an amount never leaves its currency at the end of a line.
    return num(value) + "\u00a0" + settings.currency;
  }

  /** Persian/Arabic digits to ASCII, separators and spaces removed; "" when not a whole number. */
  function parseAmount(value) {
    const ascii = String(value || "")
      .replace(/[۰-۹]/g, (d) => String(d.charCodeAt(0) - 0x06f0))
      .replace(/[٠-٩]/g, (d) => String(d.charCodeAt(0) - 0x0660))
      .replace(/[,٬،\s]/g, "");
    return /^\d{1,12}$/.test(ascii) ? Number(ascii) : null;
  }

  function setCurrency(value) {
    settings.currency = String(value || "تومان");
  }

  /** The currency word money() adds, for layouts that show it apart from the figure. */
  function currency() {
    return settings.currency;
  }

  /** Persian digits in labels the server builds with ASCII digits ("27.9 از 30 گیگ"). */
  function faDigits(value) {
    return String(value == null ? "" : value).replace(/[0-9]/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[d])
      // Only a decimal mark: the full stop of a sentence stays a full stop.
      .replace(/([۰-۹])\.(?=[۰-۹])/g, "$1٫");
  }

  /** The Intl date locale for the Owner's chosen calendar (fa-number.js); plain Persian when it is missing. */
  function dateLocale() {
    const numbers = root.PanelNumbers;
    return numbers && numbers.dateLocale ? numbers.dateLocale() : "fa-IR";
  }

  // Every date in the product is read on Tehran time, whatever the phone is set to.
  const TIME_ZONE = "Asia/Tehran";
  const DAY_MS = 24 * 60 * 60 * 1000;

  function validDate(iso) {
    const d = iso ? new Date(iso) : null;
    return d && Number.isFinite(d.getTime()) ? d : null;
  }

  function dateParts(d) {
    const parts = new Intl.DateTimeFormat(dateLocale(), {
      year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: TIME_ZONE,
    }).formatToParts(d);
    const read = (type) => (parts.find((p) => p.type === type) || { value: "" }).value;
    return { date: `${read("year")}/${read("month")}/${read("day")}`, time: `${read("hour")}:${read("minute")}` };
  }

  /** A date in the Owner's chosen calendar (Jalali by default), without the time: «۱۴۰۵/۱۰/۰۳». */
  function formatDate(iso) {
    const d = validDate(iso);
    return d ? dateParts(d).date : "";
  }

  /** When something happened, as a list says it: «امروز ۱۴:۳۰», «دیروز ۰۹:۱۵», «فردا ۱۰:۰۰», else the date. */
  function formatDateTime(iso, now) {
    const d = validDate(iso);
    if (!d) return "";
    const { date, time } = dateParts(d);
    const today = Number(now) || Date.now();
    const near = [["امروز", 0], ["دیروز", -DAY_MS], ["فردا", DAY_MS]]
      .find(([, shift]) => dateParts(new Date(today + shift)).date === date);
    return near ? `${near[0]} ${time}` : date;
  }

  /** The full moment, for the details of one thing: «۱۴۰۵/۱۰/۰۳ · ۱۴:۳۰». */
  function formatMoment(iso) {
    const d = validDate(iso);
    if (!d) return "";
    const { date, time } = dateParts(d);
    return `${date} · ${time}`;
  }

  const MINUTE_MS = 60 * 1000;
  const RELATIVE_STEPS = [
    [60 * MINUTE_MS, MINUTE_MS, "minute"],
    [24 * 60 * MINUTE_MS, 60 * MINUTE_MS, "hour"],
    [7 * 24 * 60 * MINUTE_MS, 24 * 60 * MINUTE_MS, "day"],
  ];

  /** A past moment as «۵ دقیقه پیش» / «دیروز»; a week or more back, the Persian date. */
  function formatRelative(iso, now) {
    if (!iso) return "";
    const d = new Date(iso);
    if (!Number.isFinite(d.getTime())) return "";
    const ago = (Number(now) || Date.now()) - d.getTime();
    if (ago < MINUTE_MS) return "همین حالا";
    const step = RELATIVE_STEPS.find(([limit]) => ago < limit);
    if (!step) return formatDate(iso);
    const amount = Math.floor(ago / step[1]);
    try {
      return new Intl.RelativeTimeFormat("fa", { numeric: "auto" }).format(-amount, step[2]);
    } catch (_) {
      return formatDate(iso);
    }
  }

  function haptic(kind) {
    const tg = webApp();
    if (!tg || !tg.HapticFeedback) return;
    try {
      if (kind === "select") tg.HapticFeedback.selectionChanged();
      else tg.HapticFeedback.notificationOccurred(kind === "err" ? "error" : "success");
    } catch (_) {}
  }

  const TICK = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5.5 12.5l4.5 4.5L18.5 8"/></svg>';

  /** ``about`` is a second, quieter line: which thing it was done to. */
  function toast(message, kind, about) {
    const doc = root.document;
    if (!doc || !doc.body) return;
    const el = doc.createElement("div");
    el.className = "toast" + (kind === "err" ? " is-error" : "");
    el.setAttribute("role", kind === "err" ? "alert" : "status");
    const words = doc.createElement("span");
    words.textContent = String(message || "");
    if (kind !== "err") {
      const mark = doc.createElement("span");
      mark.className = "toast-ico";
      mark.innerHTML = TICK;
      el.appendChild(mark);
    }
    if (about) {
      const small = doc.createElement("small");
      small.dir = "auto";
      small.textContent = String(about);
      words.appendChild(small);
    }
    el.appendChild(words);
    doc.body.appendChild(el);
    root.setTimeout(() => el.remove(), 3200);
    haptic(kind === "err" ? "err" : "ok");
  }

  function confirmAction(message) {
    const tg = webApp();
    if (tg && typeof tg.showConfirm === "function") {
      return new Promise((resolve) => {
        try {
          tg.showConfirm(String(message), (ok) => resolve(!!ok));
        } catch (_) {
          resolve(!!(root.confirm && root.confirm(String(message))));
        }
      });
    }
    return Promise.resolve(!!(root.confirm && root.confirm(String(message))));
  }

  function openExternal(url) {
    const safe = safeUrl(url);
    if (!safe) return false;
    const tg = webApp();
    if (tg && typeof tg.openLink === "function") tg.openLink(safe);
    else root.open(safe, "_blank", "noopener");
    return true;
  }

  /** t.me links open inside Telegram; anything else goes through openExternal. */
  function openTelegramLink(url) {
    const safe = safeUrl(url);
    const tg = webApp();
    if (tg && typeof tg.openTelegramLink === "function" && /^https:\/\/t\.me\//i.test(safe)) {
      tg.openTelegramLink(safe);
      return true;
    }
    return openExternal(safe);
  }

  class ApiError extends Error {
    constructor(message, status, code) {
      super(message);
      this.status = status;
      // Why the server turned the request away (``X-Mini-Error``), e.g. "expired"; "" if unsaid.
      this.code = code || "";
    }
  }

  const ERROR_CODE = /^[a-z_]{1,32}$/;

  /** The server's reason header, only when it is one of its short lowercase codes. */
  function errorCode(res) {
    const raw = res && res.headers && typeof res.headers.get === "function" ? res.headers.get("X-Mini-Error") : "";
    const code = String(raw || "");
    return ERROR_CODE.test(code) ? code : "";
  }

  // Called once when the server says this page's Telegram sign-in no longer works.
  let authLostHandler = null;

  function onAuthLost(handler) {
    authLostHandler = typeof handler === "function" ? handler : null;
  }

  // Steps the person finishes in the Mini App itself (referral code, channels, terms);
  // the server names them in ``X-Mini-Error`` with a 403 (app/services/miniapp_auth.py).
  const GATE_CODES = new Set(["referral_required", "force_join", "terms"]);
  let gateHandler = null;

  function onGate(handler) {
    gateHandler = typeof handler === "function" ? handler : null;
  }

  function isGateError(err) {
    return !!err && err.status === 403 && GATE_CODES.has(err.code);
  }

  const FALLBACK_ERROR = "ارتباط با سرور برقرار نشد؛ دوباره تلاش کنید.";

  const STATUS_ERRORS = {
    401: "نشست مینی‌اپ منقضی شده؛ مینی‌اپ را ببندید و دوباره باز کنید.",
    403: "این کار برای حساب شما مجاز نیست.",
    404: "مورد درخواستی پیدا نشد.",
    422: "ورودی نامعتبر است.",
  };

  /** Short Persian server text is shown as is; internal (ASCII) details never are. */
  function errorText(data, status) {
    const raw = data && (data.detail || data.message);
    const detail = typeof raw === "string" ? raw.trim() : "";
    if (detail && detail.length <= 200 && !/^[\x00-\x7F]*$/.test(detail)) return detail;
    return STATUS_ERRORS[status] || FALLBACK_ERROR;
  }

  /** ``opts.body`` is sent as JSON; ``opts.raw`` (a Blob) is sent as is, e.g. an image. */
  async function api(path, opts) {
    const options = opts || {};
    const hasBody = options.body !== undefined;
    const raw = options.raw;
    const contentType = raw ? raw.type || "application/octet-stream" : hasBody ? "application/json" : null;
    let res;
    try {
      res = await root.fetch(path, {
        method: options.method || "GET",
        headers: {
          "X-Telegram-Init-Data": getInitData(),
          ...(shopKey() ? { "X-Mini-Shop": shopKey() } : {}),
          ...(contentType ? { "Content-Type": contentType } : {}),
        },
        body: raw || (hasBody ? JSON.stringify(options.body) : undefined),
        cache: "no-store",
        credentials: "same-origin",
      });
    } catch (_) {
      throw new ApiError(FALLBACK_ERROR, 0);
    }
    // Binary responses (receipt photos) come back as a Blob; errors are still JSON.
    if (options.blob && res.ok) return res.blob();
    const text = await res.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch (_) {
      data = null;
    }
    if (!res.ok) {
      const err = new ApiError(errorText(data, res.status), res.status, errorCode(res));
      if (res.status === 401 && authLostHandler) authLostHandler(err);
      if (isGateError(err) && gateHandler) gateHandler(err);
      throw err;
    }
    return data;
  }

  async function copyText(text) {
    const s = String(text || "");
    if (!s) return false;
    try {
      if (root.navigator && root.navigator.clipboard && root.navigator.clipboard.writeText) {
        await root.navigator.clipboard.writeText(s);
        return true;
      }
    } catch (_) {}
    const doc = root.document;
    try {
      const ta = doc.createElement("textarea");
      ta.value = s;
      ta.setAttribute("readonly", "");
      ta.className = "visually-hidden";
      doc.body.appendChild(ta);
      ta.select();
      const ok = doc.execCommand("copy");
      ta.remove();
      return !!ok;
    } catch (_) {
      return false;
    }
  }

  /** Flash «کپی شد» on the button, then restore its own label. */
  function markCopied(btn) {
    if (!btn) return;
    // Where a whole row, card or ticket copies, only its capsule changes; one without a capsule is answered by the message.
    const capsule = btn.querySelector && btn.querySelector(".copy-cap > span");
    if (capsule || /\blist-row\b/.test(String(btn.className || ""))) {
      if (capsule) markCopied(capsule);
      else toast("کپی شد");
      return;
    }
    // Only the words change: the button's icon is its own node and stays.
    const words = Array.from(btn.childNodes || []).find((node) => node.nodeType === 3 && node.textContent.trim()) || btn;
    if (!btn.dataset.copyIdle) btn.dataset.copyIdle = (words.textContent || "").trim() || "کپی لینک";
    words.textContent = "کپی شد";
    btn.classList.add("is-copied");
    if (btn._copyTimer) root.clearTimeout(btn._copyTimer);
    btn._copyTimer = root.setTimeout(() => {
      words.textContent = btn.dataset.copyIdle;
      btn.classList.remove("is-copied");
    }, 1400);
  }

  // The panel's page colour in each theme (miniapp.css --background).
  const PAGE_COLOR = Object.freeze({ dark: "#000000", light: "#f2f2f7" });

  /** Telegram's header, overscroll and bottom bar in the page colour, so no grey band frames the app. */
  function paintTelegramChrome(tg, color) {
    // Bot API 6.9 takes any colour for the header; older apps only know their own theme keys.
    const anyColor = typeof tg.isVersionAtLeast === "function" && tg.isVersionAtLeast("6.9");
    try {
      tg.setHeaderColor(anyColor ? color : "bg_color");
      tg.setBackgroundColor(anyColor ? color : "bg_color");
    } catch (_) {}
    try {
      if (typeof tg.setBottomBarColor === "function" && tg.isVersionAtLeast("7.10")) tg.setBottomBarColor(color);
    } catch (_) {}
  }

  /** Follow Telegram's light or dark mode; the colours themselves are the web panel's. */
  function applyTheme() {
    const doc = root.document;
    if (!doc || !doc.documentElement) return;
    const tg = webApp();
    const scheme = tg && tg.colorScheme === "light" ? "light" : "dark";
    doc.documentElement.setAttribute("data-theme", scheme);
    if (tg) paintTelegramChrome(tg, PAGE_COLOR[scheme]);
  }

  const ACCENT_HEX = /^#[0-9a-f]{6}$/i;

  /** The shop's accent colour on every button and highlight; "" or anything invalid keeps the default. */
  function applyBrand(brand) {
    const doc = root.document;
    const style = doc && doc.documentElement && doc.documentElement.style;
    if (!style || typeof style.setProperty !== "function") return;
    const accent = String((brand && brand.accent) || "");
    if (ACCENT_HEX.test(accent)) {
      style.setProperty("--brand-custom", accent);
    } else {
      style.removeProperty("--brand-custom");
    }
  }

  /** Telegram's top insets apply only in fullscreen; CSS reads data-fullscreen. */
  function applyFullscreen() {
    const doc = root.document;
    if (!doc || !doc.documentElement) return;
    const tg = webApp();
    doc.documentElement.setAttribute("data-fullscreen", tg && tg.isFullscreen ? "1" : "0");
  }

  /** Close the Mini App so Telegram signs a fresh session on the next open. */
  function closeApp() {
    const tg = webApp();
    if (tg && typeof tg.close === "function") {
      try {
        tg.close();
        return true;
      } catch (_) {}
    }
    return false;
  }

  const WRITE_ACCESS_ASKED = "pgmini.writeAccessAsked";

  /**
   * Someone who opened the Mini App without /start cannot get the bot's messages (receipts,
   * renewals). Telegram can ask them once; this asks at most once per device and bot.
   */
  function requestWriteAccessOnce() {
    const tg = webApp();
    const user = tg && tg.initDataUnsafe && tg.initDataUnsafe.user;
    if (!user || user.allows_write_to_pm !== false || typeof tg.requestWriteAccess !== "function") return false;
    if (typeof tg.isVersionAtLeast === "function" && !tg.isVersionAtLeast("6.9")) return false;
    const key = WRITE_ACCESS_ASKED + ":" + (shopKey() || "platform");
    try {
      if (root.localStorage.getItem(key)) return false;
      root.localStorage.setItem(key, "1");
    } catch (_) {
      return false;
    }
    try {
      tg.requestWriteAccess(() => {});
      return true;
    } catch (_) {
      return false;
    }
  }

  // Telegram's answers about a home-screen shortcut (Bot API 8.0); "unsupported" until it says otherwise.
  const HOME_SCREEN_STATUSES = new Set(["unsupported", "unknown", "added", "missed"]);
  let homeScreenStatus = "unsupported";
  let homeScreenHandler = null;

  function onHomeScreenChange(handler) {
    homeScreenHandler = typeof handler === "function" ? handler : null;
  }

  function setHomeScreenStatus(status) {
    const next = HOME_SCREEN_STATUSES.has(status) ? status : "unsupported";
    if (next === homeScreenStatus) return;
    homeScreenStatus = next;
    if (homeScreenHandler) homeScreenHandler(next);
  }

  /** Older Telegram apps load the same SDK but ignore these calls, so the version decides. */
  function homeScreenApi(tg) {
    return !!tg && typeof tg.checkHomeScreenStatus === "function" && typeof tg.addToHomeScreen === "function"
      && typeof tg.isVersionAtLeast === "function" && tg.isVersionAtLeast("8.0");
  }

  /** True when Telegram can add a shortcut and the person does not have one yet. */
  function canAddToHomeScreen() {
    return homeScreenStatus === "missed" || homeScreenStatus === "unknown";
  }

  /** Telegram's own prompt; false when this Telegram cannot add a shortcut. */
  function addToHomeScreen() {
    const tg = webApp();
    if (!homeScreenApi(tg) || !canAddToHomeScreen()) return false;
    try {
      tg.addToHomeScreen();
      return true;
    } catch (_) {
      return false;
    }
  }

  function watchHomeScreen(tg) {
    if (!homeScreenApi(tg)) return;
    try {
      tg.onEvent("homeScreenAdded", () => setHomeScreenStatus("added"));
      tg.onEvent("homeScreenChecked", (event) => setHomeScreenStatus(event && event.status));
      tg.checkHomeScreenStatus(setHomeScreenStatus);
    } catch (_) {}
  }

  let telegramInitialized = false;

  /** Once, as soon as the SDK is there (it may arrive after the first screen). */
  function initTelegram() {
    const tg = webApp();
    if (!tg || telegramInitialized) return;
    telegramInitialized = true;
    try {
      tg.ready();
      tg.expand();
    } catch (_) {}
    try {
      // Pulling down at the top refreshes the screen (pull.js) instead of collapsing the app;
      // the app still closes or collapses from Telegram's own header.
      if (typeof tg.disableVerticalSwipes === "function") tg.disableVerticalSwipes();
    } catch (_) {}
    applyTheme();
    applyFullscreen();
    try {
      tg.onEvent("themeChanged", applyTheme);
      tg.onEvent("fullscreenChanged", applyFullscreen);
    } catch (_) {}
    watchHomeScreen(tg);
  }

  /** A random key of one action, so the server does it once however often it arrives. */
  function newRequestKey() {
    const bytes = new Uint8Array(16);
    root.crypto.getRandomValues(bytes);
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  const core = Object.freeze({
    webApp, getInitData, outsideTelegram, botUsername, whenTelegram, sdkPending, sdkFailed, shopKey, esc, safeUrl, safePanelPath, num, money, parseAmount, setCurrency, currency, formatDateTime, formatDate, formatMoment, formatRelative, faDigits,
    newRequestKey, haptic, toast, confirmAction, openExternal, openTelegramLink, api, ApiError, onAuthLost, onGate, isGateError, closeApp, copyText, markCopied,
    applyTheme, applyBrand, initTelegram, requestWriteAccessOnce,
    onHomeScreenChange, canAddToHomeScreen, addToHomeScreen,
  });
  root.PGMini = Object.assign(root.PGMini || {}, { core });
})(typeof window === "object" ? window : globalThis);
