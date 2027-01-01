/* Mini App shell: routing, screens per role, bottom sheet and user actions. */
(function (root) {
  "use strict";

  const { core, render: R, home: H, staff: S, onboarding: O } = root.PGMini;
  const doc = root.document;

  const SEARCH_DEBOUNCE_MS = 350;
  // How long the first screen waits for the Telegram SDK before going on without it.
  const SDK_WAIT_MS = 2500;
  const ACTIVITY_PAGE = 20;
  const ACTIVITY_MORE = 50;
  // Links saved before the redesign keep working.
  const LEGACY_VIEWS = new Map([["wallet", "account"], ["ops", "store"], ["review", "finance"], ["desk", "customers"]]);
  const UNKNOWN_OUTCOME = "نتیجهٔ درخواست مشخص نشد. پیش از تلاش دوباره، سرویس‌ها و تراکنش‌ها را بررسی کنید.";
  const BUY_UNKNOWN_OUTCOME = "نتیجهٔ خرید مشخص نشد؛ سرویس‌ها را ببینید. اگر انجام نشده بود دوباره بخرید؛ همان خرید دو بار انجام نمی‌شود.";
  const ALREADY_BOUGHT = "خرید قبلی شما انجام شده بود و مبلغی کم نشد. برای یک سرویس دیگر دوباره بخرید.";
  const PLAN_CHANGE_UNKNOWN_OUTCOME = "نتیجهٔ تغییر پلن مشخص نشد. دوباره پرداخت را بزنید؛ این تغییر فقط یک بار انجام می‌شود.";
  const RENEW_UNKNOWN_OUTCOME = "نتیجهٔ تمدید مشخص نشد. دوباره «تأیید» را بزنید؛ این تمدید فقط یک بار انجام می‌شود.";
  const ADDON_UNKNOWN_OUTCOME = "نتیجهٔ افزایش مشخص نشد. دوباره «تأیید» را بزنید؛ این خرید فقط یک بار انجام می‌شود.";

  const els = {};
  const state = {
    me: null,
    // Typed service name, kept across checkout re-renders until a purchase finishes.
    serviceName: "",
    // The request key of each purchase whose result is not known yet, by payment way and plan.
    openPurchases: new Map(),
    view: "home",
    serviceId: null,
    ticketId: null,
    tickets: new Map(),
    resources: {},
    services: null,
    details: new Map(),
    selectedPlanId: null,
    activityLimit: ACTIVITY_PAGE,
    renewPreview: null,
    renewChoices: null,
    addonPreview: null,
    // The open reservation sheet: {serviceId, data}, so a picked plan shows its confirm step.
    reservation: null,
    topupCurrent: null,
    wheelResult: null,
    checkout: null,
    // The custom plan being chosen: {gb, days, quote, seq}; kept while the shop screen is open.
    custom: null,
    customTimer: null,
    addonPacks: [],
    clubHistory: null,
    // The customer's orders: pages loaded so far and the cursor of the next older page.
    orders: null,
    // Published server checks: pages loaded so far and the cursor of the next one.
    servers: null,
    // Staff ticket desk: the list tab, its pages, and the open ticket with its load state.
    desk: null,
    deskTab: "waiting",
    // Which screen each one below a tab was opened from, so Back returns there.
    openedFrom: new Map(),
    deskTicketId: null,
    deskTicket: null,
    // The onboarding step on screen (referral, channels or terms), and the code typed for it.
    onboarding: null,
    onboardingCode: "",
    // The person tapped «افزودن به صفحهٔ اصلی»; Telegram's "added" then gets a confirmation.
    homeScreenAsked: false,
    sheet: null,
    sheetSeq: 0,
    // The screen the page shows now; a redraw of it does not replay the slide-in.
    shownView: null,
    viewSeq: 0,
    busy: new Set(),
    searchTimer: null,
    backBound: false,
    // The tab bar as last drawn, so it is redrawn (and animated) only when it changes.
    nav: { key: "", active: null },
  };

  /* ---------- helpers ---------- */

  function persona() {
    return (state.me && state.me.persona) || "user";
  }

  function commerce() {
    return !!(state.me && state.me.commerce_allowed);
  }

  function customer() {
    return (state.me && state.me.customer) || {};
  }

  /** A shop's Mini App lists the sections it has opened; the platform Mini App has them all. */
  function can(section) {
    const sections = state.me && state.me.sections;
    return !Array.isArray(sections) || sections.includes(section);
  }

  function features() {
    const c = customer();
    return {
      walletPay: !!c.wallet_pay_enabled, qr: !!c.qr_enabled, topup: can("topup"), gift: can("codes"),
      manage: can("manage"), shop: can("shop"), club: can("club"),
    };
  }

  /** Name field, staff free button and code field of the checkout card (server decides; see /api/mini/me). */
  function checkoutOptions() {
    const c = customer().checkout || {};
    return {
      nameRequired: !!c.service_name_required, staffFree: !!c.staff_free,
      discountCode: !!c.discount_code_enabled, name: state.serviceName,
    };
  }

  /** The name to send, or null after telling the buyer what is wrong (only when a name is required). */
  function serviceNameForPurchase() {
    if (!checkoutOptions().nameRequired) return undefined;
    const name = R.validServiceName(state.serviceName);
    if (name) return name;
    core.toast(state.serviceName ? "نام سرویس معتبر نیست: حروف انگلیسی کوچک، عدد و _ ؛ ۳ تا ۲۰ نویسه" : "نام سرویس را وارد کنید", "err");
    const input = doc.querySelector("[data-input=service-name]");
    if (input) input.focus();
    return null;
  }

  /** [0, 1) from the browser's secure generator (falls back where it is missing). */
  function secureRandom() {
    const c = root.crypto;
    if (c && c.getRandomValues) return c.getRandomValues(new Uint32Array(1))[0] / 4294967296;
    return Math.random();
  }

  function fillRandomServiceName() {
    state.serviceName = R.randomServiceName(secureRandom);
    const input = doc.querySelector("[data-input=service-name]");
    if (input) input.value = state.serviceName;
    core.haptic("select");
  }

  /** «Buy a service» empty-state button, only where buying is open. */
  function buyCta(label) {
    return can("shop") ? { view: "shop", label } : null;
  }

  function homeViewId() {
    const nav = (state.me && state.me.nav) || [];
    return nav.length ? nav[0].id : "home";
  }

  // Screens below a tab: where Back goes when the screen was not opened from another one, and the tab that stays lit.
  const SUB_VIEWS = new Map([
    ["service", { parent: "services", tab: "services" }],
    ["support", { parent: "account", tab: "account" }],
    ["club", { parent: "account", tab: "account" }],
    ["wheel", { parent: "club", tab: "account" }],
    ["ticket", { parent: "support", tab: "account" }],
    ["orders", { parent: "account", tab: "account" }],
    ["servers", { parent: "support", tab: "account" }],
  ]);

  // A shop's owner is a customer too: those screens sit below «تنظیمات», and the desk's below «مشتری‌ها».
  const STAFF_SUB_VIEWS = new Map([
    ["subscription", { parent: "settings", tab: "settings" }],
    ["services", { parent: "settings", tab: "settings" }],
    ["shop", { parent: "settings", tab: "settings" }],
    ["account", { parent: "settings", tab: "settings" }],
    ["desk-ticket", { parent: "customers", tab: "customers" }],
    ...Object.keys(root.PGMini.STORE_VIEWS).map((view) => [view, { parent: "store", tab: "store" }]),
    ["nodes", { parent: "settings", tab: "settings" }],
  ]);
  const VIEW_NAMES = { home: "خانه", customers: "مشتری‌ها", finance: "مالی", store: "فروشگاه", settings: "تنظیمات",
    services: "سرویس‌ها", shop: "خرید سرویس", account: "حساب", support: "پشتیبانی", club: "باشگاه", wheel: "گردونه",
    orders: "سفارش‌ها", servers: "وضعیت سرورها", subscription: "اشتراک نمایندگی", ...root.PGMini.STORE_VIEWS };
  const OWN_VIEWS = new Set(["services", "shop", "account"]);

  // Sub-screens that belong to a section a shop's Mini App may not have opened yet.
  const VIEW_SECTIONS = new Map([["support", "support"], ["ticket", "support"], ["club", "club"], ["wheel", "club"], ["orders", "activity"], ["servers", "support"], ["shop", "shop"]]);

  /** An admin or a shop's owner: their tabs are the panel's areas, not the customer's. */
  function isStaff() {
    return ((state.me && state.me.nav) || []).some((n) => n.id === "settings");
  }

  function subView(view) {
    if (!isStaff()) return SUB_VIEWS.get(view);
    const own = SUB_VIEWS.get(view);
    return STAFF_SUB_VIEWS.get(view) || (own && { parent: own.parent, tab: "settings" });
  }

  /** Where Back leads: the screen this one was opened from, else its place in the menu; "" on a tab. */
  function backView(view) {
    const sub = subView(view);
    if (!sub) return "";
    const from = state.openedFrom.get(view);
    return from && viewAllowed(from) ? from : sub.parent;
  }

  /** Remember where a screen below a tab was opened from. One that needs an id cannot be opened again by its name. */
  function rememberOrigin(from, next) {
    if (!state.viewSeq || from === next || !subView(next)) return;
    if (state.openedFrom.get(from) === next || subView(from)?.parent === next) return;
    if (VIEW_NAMES[from]) state.openedFrom.set(next, from);
    else state.openedFrom.delete(next);
  }

  function navTab(view) {
    const sub = subView(view);
    return sub ? sub.tab : view;
  }

  /** The reseller's own package is bought on the platform, never inside the shop's Mini App. */
  function hasSubscription() {
    return persona() === "reseller" && commerce() && !(state.me && state.me.shop);
  }

  /** A page of «فروشگاه»; the server says what each person sees on it. */
  function isStoreView(view) {
    return Object.prototype.hasOwnProperty.call(root.PGMini.STORE_VIEWS, view);
  }

  function viewAllowed(view) {
    // The server decides who answers tickets; the screen shows its answer (including a refusal).
    if (view === "desk-ticket" || isStoreView(view)) return isStaff();
    if (view === "subscription") return hasSubscription();
    if (VIEW_SECTIONS.has(view) && !can(VIEW_SECTIONS.get(view))) return false;
    if (SUB_VIEWS.has(view) || (isStaff() && OWN_VIEWS.has(view))) return commerce();
    return ((state.me && state.me.nav) || []).some((n) => n.id === view);
  }

  function intAttr(el, name) {
    const n = Number(el.getAttribute(name));
    return Number.isInteger(n) && n > 0 ? n : 0;
  }

  /** Run one action at a time per key; the trigger stays disabled while it runs. */
  async function guarded(key, trigger, fn) {
    if (state.busy.has(key)) return;
    state.busy.add(key);
    if (trigger) trigger.disabled = true;
    try {
      await fn();
    } finally {
      state.busy.delete(key);
      if (trigger && trigger.isConnected) trigger.disabled = false;
    }
  }

  /* ---------- resources ---------- */

  const FETCHERS = {
    plans: () => core.api("/api/mini/plans"),
    activity: () => core.api("/api/mini/activity?limit=" + state.activityLimit),
    ops: () => core.api("/api/mini/ops"),
    topup: () => core.api("/api/mini/topup"),
    support: () => core.api("/api/mini/support"),
    guides: () => core.api("/api/mini/guides"),
    club: () => core.api("/api/mini/club"),
    wheel: () => core.api("/api/mini/club/wheel"),
    cashback: () => core.api("/api/mini/cashback"),
    gifts: () => core.api("/api/mini/gifts"),
    resub: () => core.api("/api/mini/reseller/subscription"),
  };

  const inflight = new Map();

  // Which screen is showing a loading picture for a request an earlier screen started.
  const waiting = new Map();

  /** Load a shared resource once (callers share one request); re-render the view when it settles. */
  function ensure(name) {
    const current = state.resources[name];
    if (current && current.status === "ready") return Promise.resolve(current);
    if (inflight.has(name)) return inflight.get(name);
    state.resources[name] = { status: "loading" };
    const seq = state.viewSeq;
    const request = (async () => {
      let result;
      try {
        result = { status: "ready", data: await FETCHERS[name]() };
      } catch (err) {
        result = { status: "error", error: err.message };
      }
      // An invalidated request must not overwrite newer state.
      if (inflight.get(name) !== request) return result;
      inflight.delete(name);
      state.resources[name] = result;
      const shown = waiting.get(name);
      waiting.delete(name);
      if (seq === state.viewSeq || shown === state.viewSeq) renderView();
      return result;
    })();
    inflight.set(name, request);
    return request;
  }

  function invalidate(name) {
    delete state.resources[name];
    inflight.delete(name);
  }

  function resource(name) {
    const r = state.resources[name];
    if (!r) {
      ensure(name);
      return { status: "loading" };
    }
    // The request was started by the screen before this one: this screen is drawn again when it lands.
    if (r.status === "loading") waiting.set(name, state.viewSeq);
    return r;
  }

  function invalidateCommerce() {
    invalidate("activity");
    invalidate("cashback");
    state.services = null;
    state.details.clear();
  }

  async function reloadMe() {
    const me = await core.api("/api/mini/me");
    applyMe(me);
  }

  function applyMe(me) {
    state.me = me;
    core.setCurrency(me.currency);
    core.applyBrand(me.brand);
    renderNav();
  }

  /** Draw the tab bar only when the tabs or the current tab change; the old tab animates out. */
  function renderNav() {
    const nav = (state.me && state.me.nav) || [];
    els.nav.hidden = !nav.length;
    doc.body.classList.toggle("no-tabbar", !nav.length);
    const active = navTab(state.view);
    const key = JSON.stringify(nav);
    if (key === state.nav.key && active === state.nav.active) return;
    const previous = key === state.nav.key ? state.nav.active : null;
    els.nav.innerHTML = R.navHtml(nav, active, previous);
    state.nav = { key, active };
  }

  /** The shop's brand; a shop without a saved brand still shows its own name. */
  function brand() {
    const b = (state.me && state.me.brand) || {};
    const shop = state.me && state.me.shop;
    return { ...b, name: b.name || (shop && shop.name) || "" };
  }

  /* ---------- routing and back button ---------- */

  /** The route part of the address; Telegram's own ``tgWebApp…`` parameters are not a route. */
  function routeHash() {
    const raw = String(root.location.hash || "").replace(/^#/, "").split("?")[0];
    return raw.startsWith("tgWebApp") ? "" : raw.split("&")[0];
  }

  function hashRoute() {
    const raw = routeHash();
    const match = /^(service|ticket|desk-ticket)\/(\d{1,10})$/.exec(raw);
    if (match && match[1] === "service") return { view: "service", serviceId: Number(match[2]) };
    if (match && match[1] === "desk-ticket") return { view: "desk-ticket", ticketId: Number(match[2]) };
    if (match) return { view: "ticket", ticketId: Number(match[2]) };
    return { view: LEGACY_VIEWS.get(raw) || raw || "home" };
  }

  function go(view, opts) {
    const options = opts || {};
    const next = viewAllowed(view) ? view : homeViewId();
    closeSheet();
    if (state.view === "shop" && next !== "shop") dropCheckout();
    if (!options.isBack) rememberOrigin(state.view, next);
    state.view = next;
    state.serviceId = next === "service" ? Number(options.serviceId) || null : null;
    // The detail screen always shows live usage, so each visit reads it again.
    if (state.serviceId) state.details.delete(state.serviceId);
    state.ticketId = next === "ticket" ? Number(options.ticketId) || null : null;
    if (state.ticketId) state.tickets.delete(state.ticketId);
    // Purchases carry the generation of the load, so each visit reads the package again.
    if (next === "subscription") invalidate("resub");
    // A visit shows the orders as they are now (a pending one may have been delivered meanwhile).
    if (next === "orders") state.orders = null;
    if (next === "servers") state.servers = null;
    if (next === "customers") state.desk = null;
    if (next === "customers" || next === "finance" || next === "store") desk.reset();
    if (next === "desk-ticket") desk.showSupport();
    state.deskTicketId = next === "desk-ticket" ? Number(options.ticketId) || null : null;
    state.deskTicket = null;
    if (next === "service" && !state.serviceId) state.view = "services";
    if (next === "ticket" && !state.ticketId) state.view = "support";
    if (next === "desk-ticket" && !state.deskTicketId) state.view = "customers";
    const hash = state.view === "service" ? "service/" + state.serviceId
      : state.view === "ticket" ? "ticket/" + state.ticketId
        : state.view === "desk-ticket" ? "desk-ticket/" + state.deskTicketId : state.view;
    // Until the SDK has loaded or failed, the address still holds the parameters it reads.
    if (!core.sdkPending() && String(root.location.hash || "").replace(/^#/, "") !== hash) {
      root.history.replaceState(null, "", "#" + hash);
    }
    state.viewSeq += 1;
    renderNav();
    renderView();
    root.scrollTo(0, 0);
    syncTelegramBackButton();
  }

  function hasOpenOverlay() {
    return !!state.sheet;
  }

  function closeOpenOverlays() {
    if (!state.sheet) return false;
    leaveSheet();
    return true;
  }

  /**
   * Android/iOS system back only navigates *inside* a Mini App when
   * Telegram.WebApp.BackButton is visible. Without show()+onClick, the OS
   * back key closes the WebApp. Chat bots cannot intercept hardware back —
   * only this WebApp API can.
   */
  function syncTelegramBackButton() {
    const tg = core.webApp();
    if (!tg || !tg.BackButton) return;
    const show = hasOpenOverlay() || (state.me && state.view !== homeViewId());
    try {
      if (show) tg.BackButton.show();
      else tg.BackButton.hide();
    } catch (_) {}
  }

  function goBack() {
    const target = backView(state.view) || homeViewId();
    if (state.view !== target) go(target, { isBack: true });
  }

  function onTelegramBack() {
    if (closeOpenOverlays()) return;
    goBack();
  }

  function bindTelegramBackButton() {
    const tg = core.webApp();
    if (!tg || !tg.BackButton || state.backBound) return;
    state.backBound = true;
    try {
      tg.BackButton.onClick(onTelegramBack);
    } catch (_) {
      try {
        tg.onEvent("backButtonClicked", onTelegramBack);
      } catch (__) {}
    }
  }

  /* ---------- bottom sheet ---------- */

  function openSheet(kind, title, bodyHtml, ctx) {
    state.sheetSeq += 1;
    // ``kind`` is last: a context key of the same name must never replace the sheet's own kind.
    state.sheet = { ...(ctx || {}), kind };
    els.sheetTitle.textContent = title;
    els.sheetBody.innerHTML = bodyHtml;
    setPopTone(ctx && ctx.pop);
    els.sheet.hidden = false;
    // A window opened from another starts at its top, wherever the last one was scrolled to.
    if (els.sheetBody.parentElement) els.sheetBody.parentElement.scrollTop = 0;
    doc.body.classList.add("has-sheet");
    // Focus goes to the close button, never a field: a field would raise the keyboard while the
    // sheet slides in, and the resize makes the opening stutter.
    els.sheetClose.focus({ preventScroll: true });
    syncTelegramBackButton();
    return state.sheetSeq;
  }

  // A result popup is the sheet centred, with a tone: green for a prize, red for none.
  const POP_TONES = new Set(["won", "lost"]);

  function setPopTone(tone) {
    const pop = POP_TONES.has(tone) ? tone : "";
    els.sheet.classList.toggle("is-pop", !!pop);
    els.sheet.classList.remove("is-still");
    if (pop) els.sheet.dataset.pop = pop;
    else delete els.sheet.dataset.pop;
  }

  /** The person's own way out of a window: one step back when another window opened it, else closed. */
  function leaveSheet() {
    const back = state.sheet && state.sheet.back;
    if (back) back();
    else closeSheet();
  }

  /** Replace the sheet body only if the same sheet is still open. */
  function setSheetBody(seq, html) {
    if (seq !== state.sheetSeq || !state.sheet) return false;
    els.sheetBody.innerHTML = html;
    return true;
  }

  function closeSheet() {
    if (!state.sheet) return;
    state.sheet = null;
    state.sheetSeq += 1;
    state.renewPreview = null;
    state.renewChoices = null;
    state.addonPreview = null;
    state.topupCurrent = null;
    state.wheelResult = null;
    desk.windowClosed();
    els.sheet.hidden = true;
    els.sheetBody.innerHTML = "";
    setPopTone("");
    doc.body.classList.remove("has-sheet");
    syncTelegramBackButton();
  }

  /* ---------- views ---------- */

  /** The screen's header; below a tab its title is the way back. ``endHtml``: round buttons of ``R.headButtonHtml``. */
  function viewHead(title, endHtml) {
    return R.headHtml({ title, back: VIEW_NAMES[backView(state.view)] || "", endHtml });
  }

  function settled(r, rows, retry) {
    if (r.status === "loading") return R.loadingHtml(rows);
    if (r.status === "error") return R.errorHtml(r.error, retry);
    return null;
  }

  /** The service the home opens on: the running one that ends first, else the latest. */
  function primaryService(home) {
    return home.primary || (home.attention || [])[0] || (home.recent || [])[0] || null;
  }

  /** The live reading of the home's service; it is read once and drawn when it lands. */
  function primaryLive(service) {
    if (!service) return null;
    const id = Number(service.id) || 0;
    if (!state.details.has(id)) loadDetail(id);
    return state.details.get(id);
  }

  /** The wheel is open in this Mini App (its club and wheel switches are both on). */
  function wheelOpen() {
    const w = customer().wheel;
    return !!(w && w.enabled);
  }

  /** Free and won spins waiting, shown on the wheel shortcut. */
  function wheelBadge() {
    const n = Number((customer().wheel || {}).free_spins);
    return Number.isInteger(n) && n > 0 ? n : 0;
  }

  /** «جایزه‌ها»: the club takes the gift code too; without the club the tile opens the code form itself. */
  function rewardsShortcut() {
    const { gift, club } = features();
    const badges = customer().badges || {};
    if (club) return { action: "goto", attrs: { view: "club" }, tile: "gift", label: "جایزه‌ها", count: badges.club };
    return gift && { action: "gift-code", tile: "gift", label: "کد هدیه" };
  }

  /** The home's shortcuts, only those this Mini App has opened. */
  function customerShortcuts(service) {
    return [
      features().shop && { action: "goto", attrs: { view: "shop" }, tile: "shop", label: "خرید" },
      can("guides") && { action: "guides", attrs: { id: service ? Number(service.id) || 0 : 0 }, tile: "book", label: "آموزش" },
      rewardsShortcut(),
      can("club") && wheelOpen() && { action: "goto", attrs: { view: "wheel" }, tile: "wheel", label: "گردونه", count: wheelBadge() },
    ];
  }

  function customerHomeHtml() {
    const c = customer();
    const home = c.home || {};
    const service = primaryService(home);
    const support = can("support") ? R.headButtonHtml("chat", "پشتیبانی", "goto", { attrs: { view: "support" }, count: (c.badges || {}).support }) : "";
    return R.brandHeaderHtml(brand(), support) + H.homeHtml({
      customer: c, home, live: primaryLive(service), features: features(), notice: brand().notice,
      shortcuts: customerShortcuts(service), buyCta: buyCta("خرید اولین سرویس"),
    });
  }

  /* ---------- staff: the panel's areas ---------- */

  /** A staff screen under its header, once the desk's data is there. */
  function staffView(head, body) {
    const r = resource("ops");
    return head + (settled(r, 3, "retry") || body(r.data));
  }

  function staffHomeHtml() {
    const ops = state.resources.ops;
    const count = S.workCount(ops && ops.status === "ready" ? ops.data : null);
    const bell = R.headButtonHtml("bell", "منتظر شما", "staff-work", { count });
    const ownPackage = hasSubscription() ? resource("resub") : null;
    return staffView(R.brandHeaderHtml(brand(), bell, desk.searchButtonHtml()), (data) => S.homeHtml({
      ops: data, capacity: ownPackage && ownPackage.status === "ready" ? ownPackage.data : null,
    }));
  }

  /** The areas' header: the search of the whole shop at the right of the title, ``endHtml`` at the other side. */
  function areaHead(title, iconName, endHtml) {
    return R.headHtml({ title, iconName, startHtml: desk.searchButtonHtml(), endHtml });
  }

  function customersViewHtml() {
    return staffView(areaHead("مشتری‌ها", "users", desk.addButtonHtml()), (ops) =>
      desk.customersHtml(ops, () => pagedBodyHtml("desk", (items, hasMore) => R.deskListHtml(items, hasMore, state.deskTab, state.desk.total))));
  }

  function financeViewHtml() {
    return staffView(areaHead("مالی", "coins"), (ops) => desk.financeHtml(ops, S.otherWorkHtml(ops)));
  }

  function storeViewHtml() {
    return staffView(areaHead("فروشگاه", "shop"), () => desk.storeHtml());
  }

  function storePageViewHtml() {
    const { view } = state;
    return staffView(R.headHtml({ title: VIEW_NAMES[view], back: VIEW_NAMES[backView(view)] || "", endHtml: desk.storeAddHtml(view) }), () => desk.storePageHtml(view));
  }

  /** What a shop's owner has here as a customer of their own; the platform admin buys nothing in the Mini App. */
  function ownAccountRows() {
    if (!commerce()) return [];
    const c = customer();
    return [
      { title: "کیف پول", tile: "wallet", valueHtml: R.moneyHtml(c.wallet), attrs: { view: "account" } },
      hasSubscription() && { title: "اشتراک نمایندگی", tile: ["card", "orange"], attrs: { view: "subscription" } },
      { title: "سرویس‌های من", tile: "svc", value: core.num((c.home || {}).service_count || 0), attrs: { view: "services" } },
      can("shop") && { title: "خرید سرویس", tile: "shop", attrs: { view: "shop" } },
    ].filter(Boolean);
  }

  function settingsViewHtml() {
    return staffView(areaHead("تنظیمات", "gear"), (ops) => S.settingsHtml(ops, ownAccountRows(), desk.settingsHtml()));
  }

  function showWaitingWork() {
    const ops = state.resources.ops;
    if (ops && ops.status === "ready") openSheet("work", "منتظر شما", S.allWorkHtml(ops.data), { reopen: showWaitingWork });
  }

  function servicesViewHtml() {
    const q = (state.services && state.services.q) || "";
    return viewHead("سرویس‌ها")
      + `<label class="search-field">${R.icon("search", 18)}<span class="visually-hidden">جست‌وجوی نام سرویس</span>
          <input type="search" data-input="service-search" maxlength="64" placeholder="جست‌وجوی نام سرویس" value="${core.esc(q)}" dir="auto"></label>
        <div id="svc-list" class="svc-stack">${serviceListHtml()}</div>`;
  }

  function serviceListHtml() {
    const s = state.services;
    if (!s || (s.status === "loading" && !s.items.length)) return R.loadingHtml(3);
    if (s.status === "error" && !s.items.length) return R.errorHtml(s.error, "retry");
    const add = s.canImport && !s.q
      ? `<button type="button" class="btn ghost block" data-action="service-import">${R.icon("plus", 18)}افزودن سرویس قبلی</button>` : "";
    if (!s.items.length) {
      return s.q
        ? R.emptyHtml(["search", "gray"], "سرویسی با این نام پیدا نشد.")
        : R.emptyHtml("svc", "هنوز سرویسی ندارید.", buyCta("خرید سرویس")) + add;
    }
    const more = s.next
      ? `<button type="button" class="btn ghost block" data-action="services-more"${s.status === "loading" ? " disabled" : ""}>${R.icon("more", 18)}${s.status === "loading" ? "در حال دریافت…" : "سرویس‌های بیشتر"}</button>`
      : "";
    const err = s.status === "error" ? R.errorHtml(s.error) : "";
    return `${R.listHtml("", s.items.map(R.serviceRowHtml), "سرویس‌ها")}${err}${more}${add}${s.q ? "" : buyButtonHtml()}`;
  }

  /** Under a list of services: buy another one, where this person may buy. */
  function buyButtonHtml() {
    const cta = buyCta("خرید سرویس");
    return cta ? `<button type="button" class="btn block" data-action="goto" data-view="${core.esc(cta.view)}">${R.icon("shop", 20)}${core.esc(cta.label)}</button>` : "";
  }

  async function loadServices(reset) {
    const prev = state.services;
    const q = prev ? prev.q : "";
    if (!reset && prev && (prev.status === "loading" || !prev.next)) return;
    const page = reset || !prev ? { items: [], next: null, q, status: "loading" } : prev;
    page.status = "loading";
    page.seq = (prev && prev.seq ? prev.seq : 0) + (reset ? 1 : 0);
    state.services = page;
    const seq = page.seq;
    renderServiceList();
    const params = new URLSearchParams();
    if (!reset && page.next) params.set("before_id", String(page.next));
    if (q) params.set("q", q);
    try {
      const data = await core.api("/api/mini/services" + (params.toString() ? "?" + params : ""));
      if (state.services !== page || page.seq !== seq) return;
      page.items = page.items.concat(data.items || []);
      page.next = data.next_before_id || null;
      if (typeof data.can_import === "boolean") page.canImport = data.can_import;
      page.status = "ready";
    } catch (err) {
      if (state.services !== page || page.seq !== seq) return;
      page.status = "error";
      page.error = err.message;
    }
    renderServiceList();
  }

  function renderServiceList() {
    if (state.view !== "services") return;
    const host = doc.getElementById("svc-list");
    if (host) host.innerHTML = serviceListHtml();
  }

  function serviceViewHtml() {
    const id = state.serviceId;
    const row = state.details.get(id);
    if (!row) {
      loadDetail(id);
      return viewHead("سرویس") + R.loadingHtml(3);
    }
    if (row.status === "loading") return viewHead("سرویس") + R.loadingHtml(3);
    if (row.status === "error") return viewHead("سرویس") + R.errorHtml(row.error, "retry");
    const refresh = R.headButtonHtml("refresh", "به‌روزرسانی اطلاعات از پنل", "refresh-service", { attrs: { id } });
    return viewHead("سرویس", refresh) + R.serviceDetailHtml(row.data, features());
  }

  async function loadDetail(id) {
    state.details.set(id, { status: "loading" });
    try {
      const data = await core.api("/api/mini/service/" + id);
      state.details.set(id, { status: "ready", data: data.service });
    } catch (err) {
      state.details.set(id, { status: "error", error: err.message });
    }
    const isShown = state.view === "home" || (state.view === "service" && state.serviceId === id);
    if (state.me && isShown) renderView();
  }

  function shopViewHtml() {
    const r = resource("plans");
    const body = settled(r, 3, "retry");
    const head = viewHead("خرید سرویس");
    if (body) return head + body;
    if (!r.data.wallet_pay_enabled) {
      return head + R.emptyHtml("wallet", "پرداخت با کیف پول خاموش است؛ خرید را از داخل ربات انجام دهید.");
    }
    const plans = r.data.plans || [];
    const offers = r.data.custom_plans || [];
    if (!customOffer() && !plans.some((p) => p.id === state.selectedPlanId)) {
      const firstPaid = plans.find((p) => !p.is_trial) || plans[0];
      state.selectedPlanId = firstPaid ? firstPaid.id : offers.length ? R.customKey(offers[0]) : null;
    }
    const tabs = R.planTabs(plans, offers);
    if (!tabs.length) return head + R.planOptionsHtml(plans, state.selectedPlanId, offers) + checkoutHostHtml();
    const tab = R.isCustomKey(state.selectedPlanId) ? "custom" : R.planGroup(selectedPlan() || {});
    return head + R.tabsHtml(tabs, tab, "plan-tab", "مدت پلن")
      + R.planOptionsHtml(plans.filter((p) => R.planGroup(p) === tab), state.selectedPlanId, tab === "custom" ? offers : [])
      + checkoutHostHtml();
  }

  function checkoutHostHtml() {
    return `<div id="checkout">${checkoutCardHtml()}</div>`;
  }

  /** A length's tab opens on its first plan, so the amount under the list is always of a plan on show. */
  function openPlanTab(tab) {
    const data = (state.resources.plans || {}).data || {};
    const first = tab === "custom" ? (data.custom_plans || [])[0] : (data.plans || []).find((p) => R.planGroup(p) === tab);
    if (!first) return;
    state.selectedPlanId = tab === "custom" ? R.customKey(first) : first.id;
    dropCheckout();
    renderView();
  }

  function checkoutCardHtml() {
    if (R.isCustomKey(state.selectedPlanId)) return customCardHtml();
    const plan = selectedPlan();
    const wallet = customer().wallet;
    return state.checkout && plan && state.checkout.planId === plan.id
      ? R.discountedCheckoutHtml(state.checkout, plan, wallet, checkoutOptions())
      : R.checkoutHtml(plan, wallet, features(), checkoutOptions());
  }

  function renderCheckout() {
    const host = doc.getElementById("checkout");
    if (host) host.innerHTML = checkoutCardHtml();
  }

  /* ---------- custom plan (پلن دلخواه) ---------- */

  /** The picked custom plan (the shop's or a category's) with its ranges, or null. */
  function customOffer() {
    const r = state.resources.plans;
    const offers = (r && r.status === "ready" && r.data.custom_plans) || [];
    return offers.find((o) => R.customKey(o) === state.selectedPlanId) || null;
  }

  function inCustomRange(offer, field, value) {
    const [min, max] = R.customFieldRange(offer, field);
    return Number.isInteger(value) && value >= min && value <= max;
  }

  /** The draft of this offer, started at the smallest size and restarted when its ranges no longer hold it. */
  function customDraft(offer) {
    const draft = state.custom;
    const key = R.customKey(offer);
    if (draft && draft.key === key && inCustomRange(offer, "gb", draft.gb) && inCustomRange(offer, "days", draft.days)) {
      return draft;
    }
    state.custom = { key, categoryId: Number(offer.category_id) || null, gb: offer.min_gb, days: offer.min_days, quote: null, seq: 0 };
    return state.custom;
  }

  function customCardHtml() {
    const offer = customOffer();
    if (!offer) return "";
    const wallet = customer().wallet;
    if (state.checkout && state.checkout.planId === state.selectedPlanId) {
      return R.customCheckoutHtml(state.checkout, offer, wallet, checkoutOptions());
    }
    const draft = customDraft(offer);
    if (!draft.quote) requestCustomQuote(0);
    return R.customPlanFormHtml(offer, draft, wallet, features(), checkoutOptions());
  }

  /** Ask the server for the price of the current draft; only the latest answer is shown. */
  function requestCustomQuote(delay) {
    const draft = state.custom;
    if (!draft) return;
    draft.quote = { status: "loading" };
    draft.seq += 1;
    const seq = draft.seq;
    root.clearTimeout(state.customTimer);
    state.customTimer = root.setTimeout(() => loadCustomQuote(draft, seq), delay);
  }

  async function loadCustomQuote(draft, seq) {
    let quote;
    try {
      const category = draft.categoryId ? `&category_id=${Number(draft.categoryId)}` : "";
      const data = await core.api(`/api/mini/custom-plan/quote?gb=${Number(draft.gb)}&days=${Number(draft.days)}${category}`);
      quote = { status: "ready", data };
    } catch (err) {
      quote = { status: "error", error: err.message };
    }
    if (state.custom !== draft || draft.seq !== seq) return;
    draft.quote = quote;
    renderCustomQuote();
  }

  /** Update the price, the low-balance note and the button in place, so typing keeps its focus. */
  function renderCustomQuote() {
    const draft = state.custom;
    if (!draft) return;
    const wallet = customer().wallet;
    const price = doc.getElementById("custom-quote");
    if (price) price.innerHTML = R.customQuoteHtml(draft.quote);
    const low = doc.getElementById("custom-low");
    if (low) low.innerHTML = R.customLowBalanceHtml(draft.quote, wallet, features());
    const submit = doc.getElementById("custom-submit");
    if (submit) submit.disabled = !R.customPayState(draft.quote, wallet).enough;
  }

  function customField(el) {
    const field = el.getAttribute("data-field");
    return field === "gb" || field === "days" ? field : null;
  }

  function stepCustom(el) {
    const offer = customOffer();
    const field = customField(el);
    const step = Number(el.getAttribute("data-step"));
    if (!offer || !state.custom || !field || (step !== 1 && step !== -1)) return;
    const next = R.stepCustomSize(offer, state.custom, field, step)[field];
    if (next === state.custom[field]) return;
    state.custom[field] = next;
    const input = doc.getElementById("custom-" + field);
    if (input) input.value = core.num(next);
    core.haptic("select");
    requestCustomQuote(SEARCH_DEBOUNCE_MS);
    renderCustomQuote();
  }

  /** Typed volume or length: a valid number is quoted (debounced), anything else says the range. */
  function typeCustomSize(el) {
    const offer = customOffer();
    const field = customField(el);
    if (!offer || !state.custom || !field) return;
    const [min, max] = R.customFieldRange(offer, field);
    const value = R.customSizeValue(el.value, min, max);
    if (value === null) {
      root.clearTimeout(state.customTimer);
      state.custom.seq += 1;
      state.custom.quote = { status: "error", error: R.customRangeError(offer, field) };
    } else {
      state.custom[field] = value;
      requestCustomQuote(SEARCH_DEBOUNCE_MS);
    }
    renderCustomQuote();
  }

  /** Leaving the field puts back the last valid number, so the screen shows what is quoted. */
  function settleCustomSize(el) {
    const field = customField(el);
    if (!state.custom || !field) return;
    el.value = core.num(state.custom[field]);
    if (!state.custom.quote || state.custom.quote.status === "error") {
      requestCustomQuote(0);
      renderCustomQuote();
    }
  }

  const CUSTOM_UNKNOWN_OUTCOME = "نتیجه مشخص نشد؛ دوباره «ادامه خرید» را بزنید. ثبت سفارش چیزی از کیف پول کم نمی‌کند.";

  async function submitCustomPlan(form) {
    const draft = state.custom;
    const offer = customOffer();
    if (!offer || !draft || draft.key !== R.customKey(offer) || !commerce()) return;
    if (!R.customPayState(draft.quote, customer().wallet).enough) return;
    const code = textField(form, "code");
    const body = { category_id: draft.categoryId, gb: draft.gb, days: draft.days, price: Number(draft.quote.data.price) };
    if (code) body.code = code;
    await guarded("custom-checkout", form.querySelector("button[type=submit]"), async () => {
      try {
        const res = await core.api("/api/mini/custom-plan/checkout", { method: "POST", body });
        const checkout = { ...res.checkout, planId: draft.key };
        if (state.view !== "shop" || state.selectedPlanId !== draft.key || state.checkout) {
          // The buyer moved on while the order was being made: release it.
          core.api(`/api/mini/checkout/${Number(checkout.order_id)}/cancel`, { method: "POST", body: {} }).catch(() => {});
          return;
        }
        state.checkout = checkout;
        core.haptic("ok");
        renderCheckout();
      } catch (err) {
        core.toast(err.status === 0 ? CUSTOM_UNKNOWN_OUTCOME : err.message, "err");
        // A changed price or range: show the current one before the next try.
        if (err.status !== 0 && state.custom === draft) {
          requestCustomQuote(0);
          renderCustomQuote();
        }
      }
    });
  }

  /** Shop staff with free checkout take the custom order without paying. */
  async function takeCustomFree(trigger) {
    const checkout = state.checkout;
    const offer = customOffer();
    if (!checkout || !offer || checkout.planId !== R.customKey(offer) || !commerce() || !checkoutOptions().staffFree) return;
    const serviceName = serviceNameForPurchase();
    if (serviceName === null) return;
    await guarded("custom-free", trigger, async () => {
      const ok = await core.confirmAction(`دریافت رایگان «${offer.name || "پلن دلخواه"}» برای خودتان؟`);
      if (!ok) return;
      try {
        const body = { service_name: serviceName };
        await core.api(`/api/mini/custom-plan/${Number(checkout.order_id)}/free`, { method: "POST", body });
        state.checkout = null;
        state.custom = null;
        state.serviceName = "";
        await afterPurchase("سرویس تحویل شد", { view: "services" });
      } catch (err) {
        core.toast(err.status === 0 ? UNKNOWN_OUTCOME : err.message, "err");
        if (err.status === 0) await showFreshState({ view: "services" });
      }
    });
  }

  function selectedPlan() {
    const r = state.resources.plans;
    const plans = (r && r.status === "ready" && r.data.plans) || [];
    return plans.find((p) => p.id === state.selectedPlanId) || null;
  }

  function accountViewHtml() {
    const r = resource("activity");
    const body = settled(r, 3, "retry");
    const items = body ? [] : r.data.items || [];
    const canMore = !body && state.activityLimit < ACTIVITY_MORE && items.length >= state.activityLimit;
    const topups = can("topup") ? resource("topup") : null;
    return viewHead("حساب") + H.accountHtml({
      user: state.me.user, customer: customer(), features: features(), can,
      activity: body || (items.length ? `<div class="card list-card">${R.activityHtml(items)}</div>` : R.emptyHtml("coins", "هنوز تراکنشی ندارید.")),
      ordersCount: body ? null : r.data.orders_count,
      topupsHtml: topups && topups.status === "ready" ? R.recentTopupsHtml(topups.data.recent, topups.data.receipt_mode) : "",
      cashbackHtml: cashbackHtml(), addHome: core.canAddToHomeScreen(),
      more: canMore ? '<button type="button" class="btn ghost block" data-action="activity-more">' + R.icon("more", 18) + "تراکنش‌های بیشتر</button>" : "",
    });
  }

  // Keyset-paged lists: the state key, the route, its cursor parameter and the answer's fields.
  const PAGED = {
    orders: { url: "/api/mini/orders", param: "before", items: "items", cursor: "next_before" },
    servers: { url: "/api/mini/connection-status", param: "after", items: "servers", cursor: "next_after" },
    desk: { url: () => "/api/mini/desk/tickets?tab=" + encodeURIComponent(state.deskTab), param: "before", items: "items", cursor: "next_before" },
  };

  function pagedBodyHtml(key, render) {
    const page = state[key];
    if (!page) {
      loadPage(key, true);
      return R.loadingHtml(3);
    }
    if (page.status === "error" && !page.items.length) return R.errorHtml(page.error, "retry");
    if (page.status === "loading" && !page.items.length) return R.loadingHtml(3);
    return render(page.items, page.next != null);
  }

  // The staff desk's list is part of «مشتری‌ها»; every other list is a screen of its own.
  const PAGE_VIEWS = { desk: "customers" };

  function ordersViewHtml() {
    return viewHead("سفارش‌های من") + pagedBodyHtml("orders", R.ordersHtml);
  }

  function serversViewHtml() {
    return viewHead("وضعیت سرورها") + pagedBodyHtml("servers", R.serversHtml);
  }

  /** First page (``fresh``) or the next one; a newer visit drops the answer of an older request. */
  async function loadPage(key, fresh) {
    const spec = PAGED[key];
    const prev = fresh ? null : state[key];
    if (prev && (prev.status === "loading" || prev.next == null)) return;
    const seq = ((state[key] && state[key].seq) || 0) + 1;
    state[key] = { items: prev ? prev.items : [], next: prev ? prev.next : null, total: prev ? prev.total : 0, status: "loading", seq };
    const base = typeof spec.url === "function" ? spec.url() : spec.url;
    const query = prev ? `${base.includes("?") ? "&" : "?"}${spec.param}=` + encodeURIComponent(prev.next) : "";
    let next;
    try {
      const data = await core.api(base + query);
      next = { items: state[key].items.concat(data[spec.items] || []), next: data[spec.cursor] ?? null, total: data.total ?? (prev ? prev.total : 0), status: "ready", seq };
    } catch (err) {
      next = { ...state[key], status: "error", error: err.message };
      if (prev) core.toast(err.message, "err");
    }
    if (!state[key] || state[key].seq !== seq) return;
    state[key] = next;
    if (state.view === (PAGE_VIEWS[key] || key)) renderView();
  }

  /* ---------- staff ticket desk ---------- */

  function openDeskFilter() {
    openSheet("desk-filter", "فیلتر تیکت‌ها", R.deskFilterHtml(state.deskTab), { reopen: openDeskFilter });
  }

  function switchDeskTab(tab) {
    closeSheet();
    if (!["waiting", "answered"].includes(tab) || tab === state.deskTab) return;
    state.deskTab = tab;
    state.desk = null;
    renderView();
  }

  function ticketHead(id, refreshAction) {
    return viewHead(`تیکت ${core.num(id)}`, R.headButtonHtml("refresh", "به‌روزرسانی گفتگو", refreshAction, { attrs: { id } }));
  }

  function deskTicketViewHtml() {
    const id = state.deskTicketId;
    const row = state.deskTicket;
    if (!row || row.id !== id) {
      loadDeskTicket(id);
      return viewHead("تیکت") + R.loadingHtml(3);
    }
    if (row.status === "loading") return viewHead("تیکت") + R.loadingHtml(3);
    if (row.status === "error") return viewHead("تیکت") + R.errorHtml(row.error, "retry");
    return ticketHead(id, "desk-refresh") + R.deskThreadHtml(row.data);
  }

  /** A newer load of the same or another ticket drops the answer of an older one. */
  async function loadDeskTicket(id) {
    if (!id) return;
    const seq = ((state.deskTicket && state.deskTicket.seq) || 0) + 1;
    state.deskTicket = { id, status: "loading", seq };
    let next;
    try {
      next = { id, status: "ready", seq, data: await core.api("/api/mini/desk/tickets/" + id) };
    } catch (err) {
      next = { id, status: "error", seq, error: err.message };
    }
    if (!state.deskTicket || state.deskTicket.seq !== seq || state.deskTicketId !== id) return;
    state.deskTicket = next;
    if (state.view === "desk-ticket") renderView();
  }

  /** A canned reply fills the box, already completed by the server; staff can still edit it before sending. */
  function fillCannedReply(trigger, index) {
    const row = state.deskTicket;
    const reply = row && row.status === "ready" && Number.isInteger(index) ? (row.data.canned || [])[index] : null;
    const form = trigger && trigger.closest ? trigger.closest("form") : null;
    const box = form && form.elements ? form.elements.body : null;
    if (!reply || !box) return;
    box.value = String(reply.body || "");
  }

  function deskChanged(id) {
    state.desk = null;
    invalidate("ops");
    return loadDeskTicket(id);
  }

  async function submitDeskReply(form) {
    const id = intAttr(form, "data-id");
    const body = textField(form, "body");
    if (!id || !body) {
      core.toast("متن پاسخ را بنویسید", "err");
      return;
    }
    await guarded("desk-reply:" + id, form.querySelector("button[type=submit]"), async () => {
      try {
        const res = await core.api(`/api/mini/desk/tickets/${id}/reply`, { method: "POST", body: { body } });
        core.toast(res.message || "پاسخ ثبت شد");
        await deskChanged(id);
      } catch (err) {
        // An unknown outcome is read back instead of resent; the server also refuses an identical repeat.
        core.toast(err.status === 0 ? "نتیجه مشخص نشد؛ گفتگو دوباره خوانده شد." : err.message, "err");
        if (err.status === 0) await loadDeskTicket(id);
      }
    });
  }

  async function closeDeskTicket(id, trigger) {
    if (!id) return;
    await guarded("desk-close:" + id, trigger, async () => {
      if (!(await core.confirmAction("این تیکت بسته شود؟ مشتری دیگر نمی‌تواند در آن پاسخ دهد مگر در مهلت بازگشایی."))) return;
      try {
        const res = await core.api(`/api/mini/desk/tickets/${id}/close`, { method: "POST", body: {} });
        core.toast(res.message || "تیکت بسته شد");
        await deskChanged(id);
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  async function closeTicket(id, trigger) {
    if (!id) return;
    await guarded("ticket-close:" + id, trigger, async () => {
      if (!(await core.confirmAction("این تیکت بسته شود؟ اگر مشکل حل شده، می‌توانید آن را ببندید."))) return;
      try {
        const res = await core.api(`/api/mini/support/tickets/${id}/close`, { method: "POST", body: {} });
        core.toast(res.message || "تیکت بسته شد");
      } catch (err) {
        core.toast(err.message, "err");
      }
      // Read back either way: an unknown outcome shows the ticket as it is now.
      invalidate("support");
      await loadTicket(id);
      refreshBadges();
    });
  }

  function supportViewHtml() {
    const r = resource("support");
    return viewHead("پشتیبانی") + (settled(r, 3, "retry") || R.supportHtml(r.data));
  }

  function clubViewHtml() {
    const r = resource("club");
    const body = settled(r, 4, "retry");
    if (body) return viewHead("باشگاه مشتریان") + body;
    if (!state.clubHistory) state.clubHistory = { items: r.data.club.history || [], hasMore: !!r.data.club.history_more };
    const wheel = resource("wheel");
    const gifts = resource("gifts");
    return viewHead("باشگاه مشتریان")
      + R.clubHtml(r.data.club, state.clubHistory, wheel.status === "ready" ? R.wheelCardHtml(wheel.data) : "",
        gifts.status === "ready" ? R.giftsCardHtml(gifts.data) : "", { giftCode: features().gift });
  }

  function wheelViewHtml() {
    const r = resource("wheel");
    const body = settled(r, 4, "retry");
    if (body) return viewHead("گردونه شانس") + body;
    const card = R.wheelCardHtml(r.data, { titled: false });
    return viewHead("گردونه شانس") + (card || R.emptyHtml("wheel", "گردونه شانس الان فعال نیست."));
  }

  function ticketViewHtml() {
    const id = state.ticketId;
    const row = state.tickets.get(id);
    if (!row) {
      loadTicket(id);
      return viewHead("تیکت") + R.loadingHtml(3);
    }
    if (row.status === "loading") return viewHead("تیکت") + R.loadingHtml(3);
    if (row.status === "error") return viewHead("تیکت") + R.errorHtml(row.error, "retry");
    return ticketHead(id, "refresh-ticket") + R.ticketThreadHtml(row.data);
  }

  async function loadTicket(id) {
    state.tickets.set(id, { status: "loading" });
    try {
      const data = await core.api("/api/mini/support/tickets/" + id);
      state.tickets.set(id, { status: "ready", data: data.ticket });
      if (data.ticket && data.ticket.has_new_answer) {
        // Opening it read the answer: the list loses its «پاسخ تازه» and the home badge drops.
        invalidate("support");
        refreshBadges();
      }
    } catch (err) {
      state.tickets.set(id, { status: "error", error: err.message });
    }
    if (state.view === "ticket" && state.ticketId === id) renderView();
  }

  /** A reseller who is also a customer finds the shop package next to their services. */
  function subscriptionViewHtml() {
    const r = resource("resub");
    return viewHead("اشتراک نمایندگی") + (settled(r, 3, "retry") || R.resellerSubscriptionHtml(r.data));
  }

  /** Re-read the subscription and the wallet after a purchase, or after a lost response. */
  async function refreshSubscription() {
    invalidate("resub");
    await reloadMe().catch((err) => core.toast(err.message, "err"));
    renderView();
  }

  function resubData() {
    const r = state.resources.resub;
    return r && r.status === "ready" ? r.data : null;
  }

  /** Confirm, then POST one purchase carrying the generation the screen was loaded with. */
  async function resellerPurchase(key, trigger, { question, path, body, done, closes }) {
    const data = resubData();
    if (!data || persona() !== "reseller") return;
    await guarded(key, trigger, async () => {
      if (!(await core.confirmAction(question))) return;
      try {
        const res = await core.api(path, { method: "POST", body: { ...body, generation: data.generation } });
        core.toast(res.message || done);
      } catch (err) {
        core.toast(err.status === 0 ? UNKNOWN_OUTCOME : err.message, "err");
      }
      // The prices in the window belong to the state before this purchase.
      if (closes) closeSheet();
      await refreshSubscription();
    });
  }

  function buyResellerPack(packId, trigger) {
    const data = resubData();
    const pack = data && (data.packs || []).find((p) => p.id === packId);
    if (!pack) return Promise.resolve();
    return resellerPurchase("respack", trigger, {
      question: `خرید بستهٔ «${pack.name}» به مبلغ ${core.money(pack.price)} از کیف پول؟ تاریخ انقضا تغییر نمی‌کند.`,
      path: "/api/mini/reseller/pack", body: { pack_id: packId }, done: "بسته اعمال شد",
    });
  }

  function buyResellerExtra(kind, amount, trigger) {
    const data = resubData();
    const offer = data && (kind === "gb" ? data.unit_gb : kind === "users" ? data.unit_users : null);
    if (!offer || !(offer.options || []).includes(amount)) return Promise.resolve();
    const unit = kind === "gb" ? "گیگ حجم" : "کاربر";
    return resellerPurchase("resextra", trigger, {
      question: `خرید ${core.num(amount)} ${unit} به مبلغ ${core.money(offer.unit_price * amount)} از کیف پول؟`,
      path: "/api/mini/reseller/extra", body: { kind, amount }, done: "ظرفیت اضافه شد",
    });
  }

  function showResellerPlans() {
    const data = resubData();
    if (data) openSheet("res-plans", "تغییر پلن", R.resellerPlansHtml(data.plans));
  }

  function resellerPlan(planId) {
    const data = resubData();
    return (data && (data.plans || []).find((one) => one.id === planId)) || null;
  }

  function pickResellerPlan(planId) {
    const plan = resellerPlan(planId);
    if (plan) setSheetBody(state.sheetSeq, R.resellerPlanWaysHtml(plan));
    else showResellerPlans();
  }

  /** Where each way is paid or chosen, and what it asks first. */
  function resellerPlanRequest(plan, offer) {
    const body = { plan_id: plan.id, amount: offer.amount };
    const price = core.money(offer.amount);
    if (offer.way === "next_period") {
      return { path: "/api/mini/reseller/next", body, done: "پلن دورهٔ بعد انتخاب شد",
        question: `در پایان همین دوره پلن شما «${plan.name}» شود و ${price} از کیف پول کم شود؟ تا آن موقع چیزی عوض نمی‌شود.` };
    }
    const question = `${price} از کیف پول کم و پلن شما همین حالا «${plan.name}» شود؟`;
    return offer.way === "renew"
      ? { path: "/api/mini/reseller/move", body, question, done: "پلن عوض شد" }
      : { path: "/api/mini/reseller/upgrade", body: { ...body, way: offer.way }, question, done: "پلن ارتقا یافت" };
  }

  function confirmResellerPlan(planId, way, trigger) {
    const plan = resellerPlan(planId);
    const offer = plan && plan.ways.find((one) => one.way === way);
    if (!offer) return Promise.resolve();
    return resellerPurchase("resplan", trigger, { ...resellerPlanRequest(plan, offer), closes: true });
  }

  function cancelNextPackage(trigger) {
    const data = resubData();
    if (!data || !data.waiting) return Promise.resolve();
    return resellerPurchase("resnext", trigger, {
      question: `پلن دورهٔ بعد («${data.waiting.name}») لغو شود؟ در پایان دوره خودکار تمدید نمی‌شود.`,
      path: "/api/mini/reseller/next/cancel", body: { change_id: data.waiting.id }, done: "پلن دورهٔ بعد لغو شد",
    });
  }

  let usage = null;

  function showUsageCap() {
    if (usage && usage.cap) openSheet("res-cap", "سقف مصرف", R.usageCapHtml(usage.cap), { reopen: showUsageCap, back: showResellerUsage });
  }

  /** ``gb`` null removes the cap; the report opens again with the new state. */
  async function saveUsageCap(gb, trigger) {
    if (gb !== null && !gb) return core.toast("سقف را با عدد گیگ بنویسید", "err");
    if (gb === null && !(await core.confirmAction("سقف مصرف برداشته شود؟"))) return undefined;
    return guarded("res-cap", trigger, async () => {
      try {
        const res = await core.api("/api/mini/reseller/usage-cap", { method: "POST", body: { gb } });
        core.toast(res.message);
        await showResellerUsage();
      } catch (err) {
        core.toast(err.status === 0 ? UNKNOWN_OUTCOME : err.message, "err");
      }
    });
  }

  async function showResellerUsage() {
    const seq = openSheet("res-usage", "گزارش مصرف", R.loadingHtml(3), { reopen: showResellerUsage });
    try {
      usage = await core.api("/api/mini/reseller/usage");
      setSheetBody(seq, R.usageReportHtml(usage, true));
    } catch (err) {
      setSheetBody(seq, R.errorHtml(err.message, "res-usage"));
    }
  }

  function renewResellerPackage(trigger) {
    const data = resubData();
    if (!data || data.renew_total === null || data.renew_total === undefined) return Promise.resolve();
    return resellerPurchase("resrenew", trigger, {
      question: `تمدید اشتراک نمایندگی به مبلغ ${core.money(data.renew_total)} از کیف پول؟ مدت اضافه و مصرف ادمین صفر می‌شود؛ مصرف مشتریان دست‌نخورده می‌ماند.${data.renew_note ? ` ${data.renew_note}` : ""}`,
      path: "/api/mini/reseller/renew", body: {}, done: "تمدید انجام شد",
    });
  }

  const VIEW_RENDERERS = {
    home: () => (isStaff() ? staffHomeHtml() : customerHomeHtml()),
    customers: customersViewHtml,
    finance: financeViewHtml,
    store: storeViewHtml,
    settings: settingsViewHtml,
    services: servicesViewHtml,
    service: serviceViewHtml,
    shop: shopViewHtml,
    account: accountViewHtml,
    support: supportViewHtml,
    club: clubViewHtml,
    ticket: ticketViewHtml,
    subscription: subscriptionViewHtml,
    orders: ordersViewHtml,
    servers: serversViewHtml,
    wheel: wheelViewHtml,
    "desk-ticket": deskTicketViewHtml,
    ...Object.fromEntries(Object.keys(root.PGMini.STORE_VIEWS).map((view) => [view, storePageViewHtml])),
  };

  function renderView() {
    if (!state.me) return;
    const renderer = VIEW_RENDERERS[state.view] || VIEW_RENDERERS.home;
    // A redraw of the screen already on show keeps still; only a newly opened one slides in.
    const entering = state.shownView !== state.view;
    state.shownView = state.view;
    els.root.innerHTML = `<div class="view${entering ? " is-entering" : ""}" data-view="${core.esc(state.view)}">${renderer()}</div>`;
    syncWheelTurn();
    if (state.view === "services" && !state.services) loadServices(true);
  }

  /* ---------- service actions ---------- */

  function detailRow(id) {
    const row = state.details.get(id);
    return row && row.status === "ready" ? row.data : null;
  }

  async function refreshService(id, trigger) {
    await guarded("refresh:" + id, trigger, async () => {
      try {
        const data = await core.api("/api/mini/service/" + id);
        state.details.set(id, { status: "ready", data: data.service });
        if (state.view === "service" && state.serviceId === id) renderView();
        if (data.service && data.service.error) core.toast(data.service.error_message || "دریافت اطلاعات سرویس ناموفق بود", "err");
        else core.toast("اطلاعات سرویس به‌روز شد");
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  async function copyLink(id, trigger) {
    const row = detailRow(id);
    const ok = row && (await core.copyText(core.safeUrl(row.subscription_url)));
    if (ok) core.markCopied(trigger);
    else core.toast("کپی نشد", "err");
  }

  function openLink(id) {
    const row = detailRow(id);
    if (!row || !core.openExternal(row.subscription_url)) core.toast("لینک معتبر نیست", "err");
  }

  async function showQr(id) {
    const seq = openSheet("qr", "QR کد اشتراک", R.loadingHtml(1), { serviceId: id });
    try {
      const data = await core.api("/api/mini/service/" + id + "/qr");
      setSheetBody(seq, R.qrHtml(data.png_base64));
    } catch (err) {
      setSheetBody(seq, R.errorHtml(err.message));
    }
  }

  async function showRenew(id) {
    const seq = openSheet("renew", "تمدید سرویس", R.loadingHtml(2), { serviceId: id });
    let data;
    try {
      data = await core.api(`/api/mini/service/${id}/renewal-options`);
    } catch (err) {
      setSheetBody(seq, R.errorHtml(err.message || "دریافت پلن‌ها ناموفق بود"));
      return;
    }
    if (seq !== state.sheetSeq) return;
    state.renewChoices = { serviceId: id, data };
    setSheetBody(seq, data.wallet_pay_enabled
      ? R.renewChoicesHtml(data, id)
      : R.emptyHtml("wallet", "پرداخت با کیف پول غیرفعال است."));
  }

  /** A category of the open renewal sheet, from the choices already loaded for that service. */
  function showRenewCategory(id, key) {
    const choices = state.renewChoices;
    const html = choices && choices.serviceId === id ? R.renewCategoryHtml(choices.data, id, key) : null;
    if (html === null) return showRenew(id);
    setSheetBody(state.sheetSeq, html);
  }

  function showRenewGroups(id) {
    const choices = state.renewChoices;
    if (!choices || choices.serviceId !== id) return showRenew(id);
    setSheetBody(state.sheetSeq, R.renewChoicesHtml(choices.data, id));
  }

  async function previewRenew(id, planId) {
    const seq = state.sheetSeq;
    state.renewPreview = null;
    setSheetBody(seq, R.loadingHtml(2));
    try {
      const preview = await core.api(`/api/mini/service/${id}/renewal-preview?plan_id=${planId}`);
      if (seq !== state.sheetSeq) return;
      state.renewPreview = { serviceId: id, planId, terms: preview.terms, price: preview.price, requestKey: preview.request_key };
      setSheetBody(seq, R.renewPreviewHtml(preview, id, planId));
    } catch (err) {
      setSheetBody(seq, R.errorHtml(err.message) + `<button type="button" class="btn ghost block" data-action="renew" data-id="${id}">${R.icon("refresh", 18)}انتخاب پلن</button>`);
    }
  }

  async function confirmRenew(id, planId, trigger) {
    const preview = state.renewPreview;
    if (!preview || preview.serviceId !== id || preview.planId !== planId || !commerce()) return;
    await guarded("renew:" + id, trigger, async () => {
      try {
        const res = await core.api("/api/mini/renew", {
          method: "POST",
          body: { service_id: id, plan_id: planId, preview: { terms: preview.terms, price: preview.price, request_key: preview.requestKey } },
        });
        await afterPurchase(res.message || "تمدید انجام شد", { serviceId: id });
      } catch (err) {
        // Keep the preview: a retry re-sends its request key, which the server
        // applies at most once, so a lost response can never renew twice.
        core.toast(err.status === 0 ? RENEW_UNKNOWN_OUTCOME : err.message, "err");
      }
    });
  }

  /** Dearer plans the service can move to now; opened again after every change of mind, so prices stay fresh. */
  async function showPlanChange(id) {
    const seq = openSheet("plan-change", "تغییر پلن", R.loadingHtml(2), { serviceId: id });
    state.planChange = null;
    try {
      const data = await core.api(`/api/mini/service/${id}/plan-change`);
      if (seq !== state.sheetSeq) return;
      state.planChange = { serviceId: id, plans: data.plans || [] };
      setSheetBody(seq, data.wallet_pay_enabled ? R.planChangeListHtml(data, id) : R.emptyHtml("wallet", "پرداخت با کیف پول غیرفعال است."));
    } catch (err) {
      setSheetBody(seq, R.errorHtml(err.message));
    }
  }

  function plannedChange(id, planId) {
    const kept = state.planChange;
    return kept && kept.serviceId === id ? kept.plans.find((p) => p.id === planId) || null : null;
  }

  function pickPlanChange(id, planId) {
    const plan = plannedChange(id, planId);
    if (plan) setSheetBody(state.sheetSeq, R.planChangeWaysHtml(plan, id));
    else showPlanChange(id);
  }

  async function confirmPlanChange(id, planId, way, trigger) {
    const plan = plannedChange(id, planId);
    const offer = plan && plan.offers.find((o) => o.way === way);
    if (!offer || !commerce()) return;
    await guarded("plan-change:" + id, trigger, async () => {
      try {
        const res = await core.api("/api/mini/plan-change", {
          method: "POST",
          body: { service_id: id, plan_id: planId, way, amount: offer.amount, request_key: offer.request_key },
        });
        await afterPurchase(res.message || "پلن سرویس تغییر کرد", { serviceId: id });
      } catch (err) {
        // The offer keeps its key, so a repeat after a lost answer finds the same order.
        core.toast(err.status === 0 ? PLAN_CHANGE_UNKNOWN_OUTCOME : err.message, "err");
      }
    });
  }

  async function showAddons(id, kind) {
    if (kind !== "volume" && kind !== "duration") return;
    const title = kind === "volume" ? "افزایش حجم" : "افزایش زمان";
    const seq = openSheet("addons", title, R.loadingHtml(2), { serviceId: id, addonKind: kind });
    state.addonPacks = [];
    state.addonPreview = null;
    try {
      const data = await core.api(`/api/mini/service/${id}/addons?kind=${encodeURIComponent(kind)}`);
      if (seq !== state.sheetSeq) return;
      if (data.kind && data.kind !== kind) throw new Error("نوع بسته‌ها با بخش انتخاب‌شده مطابقت ندارد؛ دوباره تلاش کنید");
      state.addonPacks = (data.packs || []).filter((p) => p.kind === kind);
      setSheetBody(seq, R.addonPacksHtml(state.addonPacks, id));
    } catch (err) {
      setSheetBody(seq, R.errorHtml(err.message));
    }
  }

  async function previewAddon(id, packId) {
    const sheet = state.sheet;
    const pack = state.addonPacks.find((p) => p.id === packId);
    if (!sheet || sheet.kind !== "addons" || sheet.serviceId !== id || !pack || pack.kind !== sheet.addonKind) {
      core.toast("این بسته دیگر معتبر نیست؛ فهرست را دوباره باز کنید", "err");
      return;
    }
    if (!commerce() || !features().walletPay) {
      core.toast("پرداخت با کیف پول مجاز نیست", "err");
      return;
    }
    const seq = state.sheetSeq;
    state.addonPreview = null;
    setSheetBody(seq, R.loadingHtml(2));
    try {
      const preview = await core.api(`/api/mini/service/${id}/addon-preview?pack_id=${packId}`);
      if (seq !== state.sheetSeq) return;
      if (preview.kind && preview.kind !== sheet.addonKind) {
        throw new Error("نوع بسته با بخش انتخاب‌شده مطابقت ندارد؛ دوباره تلاش کنید");
      }
      state.addonPreview = {
        serviceId: id,
        packId,
        kind: pack.kind,
        terms: preview.terms,
        price: preview.price,
        requestKey: preview.request_key,
      };
      setSheetBody(seq, R.addonPreviewHtml(preview, id, packId, pack.kind));
    } catch (err) {
      setSheetBody(
        seq,
        R.errorHtml(err.message)
          + `<button type="button" class="btn ghost block" data-action="addons" data-id="${id}" data-kind="${pack.kind}">${R.icon("swap", 18)}انتخاب بسته</button>`,
      );
    }
  }

  async function confirmAddon(id, packId, trigger) {
    const preview = state.addonPreview;
    const sheet = state.sheet;
    if (
      !preview
      || preview.serviceId !== id
      || preview.packId !== packId
      || !sheet
      || sheet.kind !== "addons"
      || sheet.serviceId !== id
      || preview.kind !== sheet.addonKind
      || !commerce()
    ) {
      return;
    }
    await guarded("addon:" + id, trigger, async () => {
      try {
        const res = await core.api("/api/mini/addon", {
          method: "POST",
          body: {
            service_id: id,
            pack_id: packId,
            kind: preview.kind,
            preview: { terms: preview.terms, price: preview.price, request_key: preview.requestKey },
          },
        });
        await afterPurchase(res.message || "بسته اضافه شد", { serviceId: id });
      } catch (err) {
        // Keep the preview: a retry re-sends its request key, which the server
        // applies at most once, so a lost response can never charge twice.
        core.toast(err.status === 0 ? ADDON_UNKNOWN_OUTCOME : err.message, "err");
      }
    });
  }

  function showServiceName(id) {
    const row = detailRow(id);
    if (!row) return;
    openSheet("service-name", "نام سرویس", R.serviceNameFormHtml(row), { serviceId: id });
  }

  /** A saved name changes every list that shows the service, so they are read again. */
  async function saveServiceName(form) {
    const id = intAttr(form, "data-id");
    const name = textField(form, "name");
    await guarded("service-name:" + id, form.querySelector("button[type=submit]"), async () => {
      try {
        const res = await core.api("/api/mini/service/" + id + "/name", { method: "POST", body: { name } });
        const row = detailRow(id);
        if (row) row.display_name = res.display_name || null;
        state.services = null;
        core.toast(res.message || "ذخیره شد");
        closeSheet();
        renderView();
        reloadMe().catch(() => {});
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  /** The switch shows the new state only after the server saved it. */
  async function toggleServiceAlerts(id, el) {
    const row = detailRow(id);
    if (!row) return;
    const enabled = !!row.alerts_muted;
    await guarded("alerts:" + id, el, async () => {
      try {
        const res = await core.api("/api/mini/service/" + id + "/alerts", { method: "POST", body: { enabled } });
        row.alerts_muted = !!res.alerts_muted;
        core.haptic("select");
        core.toast(res.message || "ذخیره شد");
        if (state.view === "service" && state.serviceId === id) renderView();
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  /** After a control changed the service on the server, read its detail again. */
  function reloadDetail(id) {
    state.details.delete(id);
    state.services = null;
    if (state.view === "service" && state.serviceId === id) loadDetail(id);
  }

  function showFreeze(id) {
    const row = detailRow(id);
    if (row) openSheet("service-freeze", "توقف موقت سرویس", R.freezeSheetHtml(row), { serviceId: id });
  }

  async function startFreeze(form) {
    const id = intAttr(form, "data-id");
    const days = Number(form.elements.days && form.elements.days.value);
    if (!Number.isInteger(days) || days < 1) return;
    await guarded("freeze:" + id, form.querySelector("button[type=submit]"), async () => {
      if (!(await core.confirmAction(`سرویس ${core.num(days)} روز متوقف شود؟ در این مدت وصل نمی‌شود.`))) return;
      try {
        const res = await core.api(`/api/mini/service/${id}/freeze`, { method: "POST", body: { days } });
        core.toast(res.message || "ثبت شد");
        closeSheet();
        reloadDetail(id);
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  async function resumeService(id, trigger) {
    await guarded("resume:" + id, trigger, async () => {
      if (!(await core.confirmAction("سرویس همین حالا دوباره فعال شود؟ روزهای باقی‌مانده از همین حالا ادامه پیدا می‌کند."))) return;
      try {
        const res = await core.api(`/api/mini/service/${id}/resume`, { method: "POST", body: {} });
        core.toast(res.message || "ثبت شد");
        reloadDetail(id);
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  // The one-time transfer link of the open sheet; kept off the page's attributes.
  let transferLink = null;

  function showTransfer(id) {
    const row = detailRow(id);
    if (!row) return;
    transferLink = null;
    openSheet("service-transfer", "انتقال سرویس", R.transferSheetHtml(row), { serviceId: id });
  }

  async function makeTransfer(id, trigger) {
    const seq = state.sheetSeq;
    await guarded("transfer:" + id, trigger, async () => {
      try {
        const res = await core.api(`/api/mini/service/${id}/transfer`, { method: "POST", body: {} });
        const row = detailRow(id);
        transferLink = { id, link: R.safeTelegramLink(res.link) };
        if (row) row.controls = { ...(row.controls || {}), transfer: "cancel" };
        setSheetBody(seq, R.transferSheetHtml(row || { id }, res));
        state.details.delete(id);
        state.services = null;
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  function currentTransferLink(id) {
    return transferLink && transferLink.id === id ? transferLink.link : "";
  }

  async function copyTransferLink(id, trigger) {
    const link = currentTransferLink(id);
    if (link && (await core.copyText(link))) core.markCopied(trigger);
    else core.toast("کپی نشد", "err");
  }

  function shareTransferLink(id) {
    const link = currentTransferLink(id);
    const text = "این لینک انتقال سرویس است؛ آن را در ربات باز کنید و بپذیرید.";
    if (!link || !core.openTelegramLink("https://t.me/share/url?url=" + encodeURIComponent(link) + "&text=" + encodeURIComponent(text))) {
      core.toast("ارسال لینک ممکن نشد", "err");
    }
  }

  async function cancelTransfer(id, trigger) {
    await guarded("transfer:" + id, trigger, async () => {
      if (!(await core.confirmAction("لینک انتقال لغو شود؟ لینکی که فرستاده‌اید دیگر کار نمی‌کند."))) return;
      try {
        const res = await core.api(`/api/mini/service/${id}/transfer/cancel`, { method: "POST", body: {} });
        core.toast(res.message || "لغو شد");
        transferLink = null;
        reloadDetail(id);
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  function showServiceImport() {
    openSheet("service-import", "افزودن سرویس قبلی", R.serviceImportFormHtml(), {});
  }

  /** The link is a bearer secret: it is sent once and cleared from the field whatever the answer. */
  async function importService(form) {
    const field = form.elements.link;
    const link = textField(form, "link");
    if (!link) return;
    await guarded("service-import", form.querySelector("button[type=submit]"), async () => {
      try {
        const res = await core.api("/api/mini/services/import", { method: "POST", body: { link } });
        if (field) field.value = "";
        core.toast(res.message || "ثبت شد");
        closeSheet();
        state.services = null;
        reloadMe().catch(() => {});
        if (res.service_id) go("service", { serviceId: Number(res.service_id) });
        else renderView();
      } catch (err) {
        if (field) field.value = "";
        core.toast(err.message, "err");
      }
    });
  }

  async function showAutomation(id) {
    const seq = openSheet("automation", "تمدید خودکار", R.loadingHtml(2), { serviceId: id });
    try {
      const data = await core.api(`/api/mini/service/${id}/automation`);
      setSheetBody(seq, R.automationHtml(data, id));
    } catch (err) {
      setSheetBody(seq, R.errorHtml(err.message));
    }
  }

  async function saveAutomation(form) {
    const id = intAttr(form, "data-id");
    const button = form.querySelector("button[type=submit]");
    await guarded("automation:" + id, button, async () => {
      const enabled = !!form.elements.enabled.checked;
      // A single radio is the field itself, chosen or not; several are a list whose value is the chosen one.
      const picked = form.elements.choice_id;
      const choiceId = picked && !(picked.type === "radio" && !picked.checked) ? Number(picked.value) || null : null;
      if (enabled && !choiceId) {
        core.toast("پلن یا بسته را انتخاب کنید", "err");
        return;
      }
      try {
        await core.api(`/api/mini/service/${id}/automation`, {
          method: "POST", body: { action: form.getAttribute("data-auto-action"), enabled, choice_id: choiceId },
        });
        core.toast("تنظیمات ذخیره شد");
        if (state.sheet && state.sheet.kind === "automation") showAutomation(id);
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  async function showReservation(id) {
    const seq = openSheet("reservation", "رزرو پلن", R.loadingHtml(2), { serviceId: id });
    try {
      const data = await core.api(`/api/mini/service/${id}/reservation`);
      state.reservation = { serviceId: id, data };
      setSheetBody(seq, R.reservationHtml(data, id));
    } catch (err) {
      setSheetBody(seq, R.errorHtml(err.message));
    }
  }

  function pickReservation(id, planId) {
    const saved = state.reservation && state.reservation.serviceId === id ? state.reservation.data : null;
    if (!saved || !state.sheet || state.sheet.kind !== "reservation") return;
    setSheetBody(state.sheetSeq, R.reservationConfirmHtml(saved, id, planId));
  }

  async function quoteReservation(form) {
    const id = intAttr(form, "data-id");
    const planId = intAttr(form, "data-plan");
    const code = textField(form, "code");
    const saved = state.reservation && state.reservation.serviceId === id ? state.reservation.data : null;
    if (!saved || !planId) return;
    if (!code) {
      core.toast("کد تخفیف را بنویسید", "err");
      return;
    }
    await guarded("reservation:" + id, form.querySelector("button[type=submit]"), async () => {
      try {
        const quote = await core.api(`/api/mini/service/${id}/reservation/quote`, { method: "POST", body: { plan_id: planId, code } });
        core.haptic("ok");
        if (state.sheet && state.sheet.kind === "reservation") setSheetBody(state.sheetSeq, R.reservationConfirmHtml(saved, id, planId, quote));
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  async function submitReservation(form) {
    const id = intAttr(form, "data-id");
    const planId = intAttr(form, "data-plan");
    const price = Number(form.getAttribute("data-price"));
    const code = form.getAttribute("data-code") || "";
    if (!id || !planId || !Number.isInteger(price) || price < 0) return;
    await guarded("reservation:" + id, form.querySelector("button[type=submit]"), async () => {
      const ok = await core.confirmAction("مبلغ همین حالا از کیف پول کم شود و این پلن برای بعد از تمام شدن سرویس رزرو شود؟");
      if (!ok) return;
      try {
        await core.api(`/api/mini/service/${id}/reservation`, { method: "POST", body: code ? { plan_id: planId, price, code } : { plan_id: planId, price } });
        core.toast("رزرو شد");
        if (state.sheet && state.sheet.kind === "reservation") showReservation(id);
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  async function submitReservationCancel(form) {
    const id = intAttr(form, "data-id");
    await guarded("reservation:" + id, form.querySelector("button[type=submit]"), async () => {
      const ok = await core.confirmAction("رزرو لغو شود؟ مبلغ رزرو به کیف پول برمی‌گردد.");
      if (!ok) return;
      try {
        await core.api(`/api/mini/service/${id}/reservation/cancel`, { method: "POST", body: {} });
        core.toast("رزرو لغو شد و مبلغ به کیف پول برگشت");
        if (state.sheet && state.sheet.kind === "reservation") showReservation(id);
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  async function showCancellation(id) {
    const seq = openSheet("cancellation", "درخواست لغو", R.loadingHtml(2), { serviceId: id });
    try {
      const data = await core.api(`/api/mini/service/${id}/cancellation`);
      setSheetBody(seq, R.cancellationHtml(data.request, id, data.offer));
    } catch (err) {
      setSheetBody(seq, R.errorHtml(err.message));
    }
  }

  async function submitCancellation(form) {
    const id = intAttr(form, "data-id");
    const button = form.querySelector("button[type=submit]");
    const reason = String(form.elements.reason.value || "").trim();
    if (!reason) return;
    await guarded("cancel:" + id, button, async () => {
      const auto = form.getAttribute("data-auto") === "1";
      const ok = await core.confirmAction(auto
        ? "سرویس همین حالا لغو و غیرفعال شود؟ این کار برگشت‌پذیر نیست."
        : "درخواست لغو این سرویس ثبت شود؟ سرویس تا تأیید اپراتور فعال می‌ماند.");
      if (!ok) return;
      try {
        await core.api(`/api/mini/service/${id}/cancellation`, { method: "POST", body: { reason } });
        core.toast(auto ? "سرویس لغو شد" : "درخواست ثبت شد");
        state.details.delete(id);
        showCancellation(id);
        if (state.view === "service" && state.serviceId === id) loadDetail(id);
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  async function showLinkReset(id) {
    const seq = openSheet("link-reset", "تغییر لینک اشتراک", R.loadingHtml(2), { serviceId: id });
    try {
      const data = await core.api(`/api/mini/service/${id}/link-reset`);
      setSheetBody(seq, R.linkResetHtml(data, id));
    } catch (err) {
      setSheetBody(seq, R.errorHtml(err.message));
    }
  }

  async function submitLinkReset(form) {
    const id = intAttr(form, "data-id");
    const button = form.querySelector("button[type=submit]");
    await guarded("link-reset:" + id, button, async () => {
      const ok = await core.confirmAction("لینک اشتراک همین حالا عوض شود؟ لینک فعلی روی همهٔ دستگاه‌ها از کار می‌افتد.");
      if (!ok) return;
      try {
        const result = await core.api(`/api/mini/service/${id}/link-reset`, { method: "POST", body: {} });
        // Reloaded even off the detail view: «کپی لینک جدید» copies from the fresh row.
        await loadDetail(id);
        if (state.sheet && state.sheet.kind === "link-reset") setSheetBody(state.sheetSeq, R.linkResetResultHtml(result, id));
        core.toast(result.status === "done" ? "لینک اشتراک عوض شد" : "درخواست ثبت شد");
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  async function showEmergency(id) {
    const seq = openSheet("emergency", "سرویس اضطراری", R.loadingHtml(2), { serviceId: id });
    try {
      setSheetBody(seq, R.emergencyHtml(await core.api(`/api/mini/service/${id}/emergency`), id));
    } catch (err) {
      setSheetBody(seq, R.errorHtml(err.message));
    }
  }

  async function submitEmergency(form) {
    const id = intAttr(form, "data-id");
    await guarded("emergency:" + id, form.querySelector("button[type=submit]"), async () => {
      try {
        const result = await core.api(`/api/mini/service/${id}/emergency`, { method: "POST", body: {} });
        if (state.sheet && state.sheet.kind === "emergency") setSheetBody(state.sheetSeq, R.emergencyResultHtml(result));
        if (result.status === "applied") await loadDetail(id);
      } catch (err) {
        core.toast(err.status === 0 ? "نتیجه مشخص نشد؛ پیش از تلاش دوباره، جزئیات سرویس را ببینید." : err.message, "err");
      }
    });
  }

  /* ---------- wallet top-up ---------- */

  const RECEIPT_MAX_SIDE = 1600;
  const RECEIPT_UNKNOWN_OUTCOME = "نتیجهٔ ارسال رسید مشخص نشد؛ «شارژهای اخیر» را بررسی کنید. هر پرداخت فقط یک رسید می‌پذیرد.";

  async function openTopup() {
    if (!commerce()) return;
    const seq = openSheet("topup", "شارژ کیف پول", R.loadingHtml(2));
    invalidate("topup");
    const r = await ensure("topup");
    if (r.status !== "ready") {
      setSheetBody(seq, R.errorHtml(r.error || "دریافت روش‌های شارژ ناموفق بود"));
      return;
    }
    setSheetBody(seq, R.topupFormHtml(r.data));
  }

  /** A typed amount always wins over the preset chip that is selected by default. */
  function topupAmount(form, options) {
    const typed = String(form.elements.custom_amount.value || "").trim();
    const preset = form.elements.preset ? String(form.elements.preset.value || "custom") : "custom";
    const amount = typed || preset === "custom" ? core.parseAmount(typed) : Number(preset);
    if (!amount || amount < options.min_amount || amount > options.max_amount) return null;
    return amount;
  }

  async function startTopup(form) {
    const r = state.resources.topup;
    if (!r || r.status !== "ready") return;
    const button = form.querySelector("button[type=submit]");
    await guarded("topup-start", button, async () => {
      const amount = topupAmount(form, r.data);
      if (!amount) {
        core.toast(`مبلغ را بین ${core.money(r.data.min_amount)} و ${core.money(r.data.max_amount)} وارد کنید`, "err");
        return;
      }
      const method = String(form.elements.method.value || "");
      const dest = form.elements["dest_" + method];
      const seq = state.sheetSeq;
      try {
        const data = await core.api("/api/mini/topup", {
          method: "POST", body: { amount, method, ...(dest ? { dest_id: String(dest.value) } : {}) },
        });
        invalidate("topup");
        state.topupCurrent = data.topup;
        setSheetBody(seq, R.topupPayHtml(data.topup));
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  function openReceiptSheet(paymentId, mode) {
    state.topupCurrent = null;
    openSheet("receipt", "ارسال رسید", R.receiptFormHtml(paymentId, mode));
  }

  /** Re-encode as a bounded JPEG: smaller upload, and the photo's location data is dropped. */
  async function prepareReceipt(file) {
    if (!file || !/^image\//.test(String(file.type || ""))) throw new Error("تصویر رسید را انتخاب کنید");
    try {
      const bitmap = await root.createImageBitmap(file);
      const scale = Math.min(1, RECEIPT_MAX_SIDE / Math.max(bitmap.width, bitmap.height));
      const canvas = doc.createElement("canvas");
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      if (bitmap.close) bitmap.close();
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
      if (blob) return blob;
    } catch (_) {
      // Fall back to the original file; the server checks type and size again.
    }
    if (file.type === "image/jpeg" || file.type === "image/png") return file;
    throw new Error("این نوع تصویر پشتیبانی نمی‌شود؛ عکس JPG یا PNG انتخاب کنید");
  }

  /** What the shop still wants before the receipt can be sent, or "" when it is enough. */
  function missingReceiptPart(mode, hasPhoto, hasText) {
    if (mode === "both" && hasPhoto && !hasText) return "متن رسید یا پیامک بانک را هم بنویسید";
    if (mode === "any") return hasPhoto || hasText ? "" : "تصویر رسید را انتخاب کنید یا متن آن را بنویسید";
    return hasPhoto ? "" : "تصویر رسید را انتخاب کنید";
  }

  async function uploadReceipt(form) {
    const paymentId = intAttr(form, "data-id");
    const button = form.querySelector("button[type=submit]");
    const files = form.elements.receipt && form.elements.receipt.files;
    const hasPhoto = Boolean(files && files.length);
    const text = String((form.elements.receipt_text && form.elements.receipt_text.value) || "").trim();
    const mode = form.getAttribute("data-mode") || "photo";
    const missing = missingReceiptPart(mode, hasPhoto, Boolean(text));
    if (!paymentId || missing) {
      core.toast(missing || "تصویر رسید را انتخاب کنید", "err");
      return;
    }
    await guarded("receipt:" + paymentId, button, async () => {
      let image;
      try {
        image = hasPhoto ? await prepareReceipt(files[0]) : null;
      } catch (err) {
        core.toast(err.message, "err");
        return;
      }
      try {
        let res = null;
        // The text goes first; with a photo it is only kept, and the photo then opens the review with both.
        if (text) res = await core.api(`/api/mini/topup/${paymentId}/receipt-text`, { method: "POST", body: { text, with_photo: hasPhoto } });
        if (hasPhoto) res = await core.api(`/api/mini/topup/${paymentId}/receipt`, { method: "POST", raw: image });
        core.toast(res.message || "رسید ثبت شد");
        closeSheet();
      } catch (err) {
        core.toast(err.status === 0 ? RECEIPT_UNKNOWN_OUTCOME : err.message, "err");
        if (err.status !== 0) return;
      }
      invalidate("topup");
      await refreshAfterChange();
      renderView();
    });
  }

  function openTopupLink() {
    const t = state.topupCurrent;
    const url = t && (t.method === "psp" ? t.checkout_url : t.gateway_link);
    const open = t && t.atlas_total ? core.openTelegramLink : core.openExternal;
    if (!open(url)) core.toast("لینک پرداخت معتبر نیست", "err");
  }

  async function checkTopup(settlementId, trigger) {
    await guarded("topup-check", trigger, async () => {
      try {
        const res = await core.api("/api/mini/topup/check", { method: "POST", body: { settlement_id: settlementId } });
        core.toast(res.message);
        if (res.outcome === "settled" || res.outcome === "closed") {
          closeSheet();
          invalidate("topup");
          await refreshAfterChange();
          renderView();
        }
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  async function copyValue(trigger) {
    const ok = await core.copyText(trigger.getAttribute("data-value"));
    if (ok) core.markCopied(trigger);
    else core.toast("کپی نشد", "err");
  }

  /* ---------- support ---------- */

  function textField(form, name) {
    const field = form.elements[name];
    return String((field && field.value) || "").trim();
  }

  async function submitNewTicket(form) {
    const subject = textField(form, "subject");
    const body = textField(form, "body");
    if (!subject || !body) {
      core.toast("موضوع و متن پیام را بنویسید", "err");
      return;
    }
    const subjectMax = Number(form.getAttribute("data-subject-max")) || 0;
    if (subjectMax > 0 && subject.length > subjectMax) {
      core.toast(`موضوع طولانی است؛ کوتاه‌تر بنویسید (حداکثر ${core.num(subjectMax)} حرف).`, "err");
      return;
    }
    await guarded("ticket-new", form.querySelector("button[type=submit]"), async () => {
      try {
        const picked = form.elements && form.elements.category;
        const payload = picked && Number(picked.value) > 0 ? { subject, body, category: Number(picked.value) } : { subject, body };
        const res = await core.api("/api/mini/support/tickets", { method: "POST", body: payload });
        core.toast(res.message || "تیکت ثبت شد");
        invalidate("support");
        go("ticket", { ticketId: res.ticket_id });
      } catch (err) {
        core.toast(err.status === 0 ? "نتیجه مشخص نشد؛ پیش از ارسال دوباره، فهرست تیکت‌ها را ببینید." : err.message, "err");
        if (err.status === 0) {
          closeSheet();
          invalidate("support");
          renderView();
        }
      }
    });
  }

  async function submitTicketReply(form) {
    const id = intAttr(form, "data-id");
    const body = textField(form, "body");
    if (!id || !body) {
      core.toast("متن پیام را بنویسید", "err");
      return;
    }
    await guarded("ticket-reply:" + id, form.querySelector("button[type=submit]"), async () => {
      try {
        await core.api(`/api/mini/support/tickets/${id}/messages`, { method: "POST", body: { body } });
        invalidate("support");
        await loadTicket(id);
        // Replying takes the ticket off «answered», so the support badge drops.
        refreshBadges();
      } catch (err) {
        core.toast(err.status === 0 ? "نتیجه مشخص نشد؛ گفتگو دوباره خوانده شد." : err.message, "err");
        if (err.status === 0) await loadTicket(id);
      }
    });
  }

  function openContact(index) {
    const r = state.resources.support;
    const contact = r && r.status === "ready" ? (r.data.contacts || [])[index] : null;
    if (!contact || !core.openTelegramLink(contact.url)) core.toast("لینک پشتیبان معتبر نیست", "err");
  }

  /* ---------- purchases ---------- */

  function showBuyConfirm(planId) {
    const plan = selectedPlan();
    if (!plan || plan.id !== planId || !commerce()) return;
    // Check the name on the card, where its field is, before the confirm sheet covers it.
    if (serviceNameForPurchase() === null) return;
    const title = plan.is_trial ? "تأیید دریافت" : "تأیید خرید";
    openSheet("buy-confirm", title, R.buyConfirmHtml(plan), { planId });
  }

  // Refusals that say nothing about an earlier try: signed out, no access now, too many requests.
  const PURCHASE_STILL_OPEN = new Set([401, 403, 409, 429]);

  /**
   * Send one purchase. Until its result is known its plan keeps the key, so buying that plan again asks for
   * the same purchase and the server does it once. A clear answer ends it: the next one is a new purchase.
   */
  async function sendPurchase(body, doneText) {
    const slot = `${body.mode || "wallet"}:${body.plan_id}`;
    const key = state.openPurchases.get(slot) || core.newRequestKey();
    state.openPurchases.set(slot, key);
    try {
      const res = await core.api("/api/mini/buy", { method: "POST", body: { ...body, request_key: key } });
      state.openPurchases.delete(slot);
      state.serviceName = "";
      await afterPurchase(res.repeated ? ALREADY_BOUGHT : doneText || res.message || "خرید انجام شد", { view: "services" });
    } catch (err) {
      const isLost = err.status === 0;
      const isRunning = err.status === 409;
      if (!isLost && !PURCHASE_STILL_OPEN.has(err.status) && err.status < 500) state.openPurchases.delete(slot);
      core.toast(isLost ? BUY_UNKNOWN_OUTCOME : err.message, "err");
      if (isLost || isRunning) await showFreshState({ view: "services" });
    }
  }

  async function confirmBuy(planId, trigger) {
    const plan = selectedPlan();
    const sheet = state.sheet;
    if (!plan || plan.id !== planId || !sheet || sheet.kind !== "buy-confirm" || sheet.planId !== planId || !commerce()) {
      return;
    }
    const serviceName = serviceNameForPurchase();
    if (serviceName === null) return;
    await guarded("buy", trigger, async () => {
      const body = { plan_id: planId, price: plan.price, service_name: serviceName };
      await sendPurchase(body);
    });
  }

  /** Shop staff with free checkout: the order is delivered at once, without paying. */
  async function buyFree(planId, trigger) {
    const plan = selectedPlan();
    if (!plan || plan.id !== planId || !commerce() || !checkoutOptions().staffFree) return;
    const serviceName = serviceNameForPurchase();
    if (serviceName === null) return;
    await guarded("buy-free", trigger, async () => {
      const ok = await core.confirmAction(`دریافت رایگان «${plan.name}» برای خودتان؟`);
      if (!ok) return;
      const body = { plan_id: planId, price: plan.price, mode: "staff_free", service_name: serviceName };
      await sendPurchase(body, "سرویس تحویل شد");
    });
  }

  /* ---------- connection guides ---------- */

  function findGuide(id) {
    const r = state.resources.guides;
    return r && r.status === "ready" ? (r.data.guides || []).find((g) => g.id === id) || null : null;
  }

  async function showGuides(serviceId) {
    const seq = state.sheet && state.sheet.kind === "guides"
      ? state.sheetSeq
      : openSheet("guides", "آموزش اتصال", R.loadingHtml(2), { serviceId });
    els.sheetTitle.textContent = "آموزش اتصال";
    const r = await ensure("guides");
    if (r.status !== "ready") {
      setSheetBody(seq, R.errorHtml(r.error || "دریافت آموزش‌ها ناموفق بود"));
      return;
    }
    setSheetBody(seq, R.guideListHtml(r.data.guides, serviceId));
  }

  function openGuide(guideId, serviceId) {
    const guide = findGuide(guideId);
    if (!guide || !state.sheet) return;
    els.sheetTitle.textContent = guide.title;
    const row = detailRow(serviceId);
    setSheetBody(state.sheetSeq, R.guideHtml(guide, serviceId, !!(row && core.safeUrl(row.subscription_url))));
  }

  function openGuideLink(guideId, index) {
    const guide = findGuide(guideId);
    const link = guide && (guide.links || [])[index];
    if (!link || !core.openTelegramLink(link.url)) core.toast("لینک معتبر نیست", "err");
  }

  async function sendGuide(guideId, trigger) {
    if (!findGuide(guideId)) return;
    await guarded("send-guide", trigger, async () => {
      try {
        const res = await core.api(`/api/mini/guides/${encodeURIComponent(guideId)}/send`, { method: "POST", body: {} });
        core.toast(res.message || "آموزش در ربات فرستاده شد");
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  /* ---------- club: invites and rewards ---------- */

  function clubData() {
    const r = state.resources.club;
    return r && r.status === "ready" ? r.data.club : null;
  }

  function findReward(id) {
    const club = clubData();
    return club ? (club.rewards || []).find((r) => r.id === id) || null : null;
  }

  /** Cashback sits under the wallet; it stays hidden while it loads or when the shop has none. */
  function cashbackHtml() {
    const r = resource("cashback");
    return r.status === "ready" ? R.cashbackCardHtml(r.data) : "";
  }

  // Matches --motion-spin in miniapp.css; the result waits for the wheel to stop.
  const WHEEL_SPIN_MS = 4200;
  // Matches the glow of .wheel-win in miniapp.css: six --motion-slow steps.
  const WHEEL_GLOW_MS = 6 * 380;
  // The result popup's entrance and its rings: --motion-pulse after --motion-fast in miniapp.css.
  const POP_SETTLE_MS = 1800;

  function prefersReducedMotion() {
    return !root.matchMedia || root.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  /** A redrawn wheel keeps the angle it stopped at instead of jumping back to the start. */
  function syncWheelTurn() {
    const disc = doc.querySelector("[data-wheel-disc]");
    if (disc) disc.style.setProperty("--wheel-turn", `${state.wheelTurn || 0}deg`);
  }

  /** Turn the drawn wheel to the prize the server chose; nothing to wait for when it is not drawn or motion is off. */
  async function turnWheelTo(prizeId) {
    const segments = (resource("wheel").data || {}).segments || [];
    const index = segments.findIndex((seg) => Number(seg.id) === Number(prizeId));
    const disc = doc.querySelector("[data-wheel-disc]");
    if (index < 0 || !disc) return;
    // Only where in the segment it stops is random; which segment is the server's draw.
    state.wheelTurn = R.wheelTurnFor(index, segments.length, state.wheelTurn, Math.random() * 2 - 1);
    disc.style.setProperty("--wheel-turn", `${state.wheelTurn}deg`);
    if (prefersReducedMotion()) return;
    // The hub stops calling for a spin while the disc turns.
    const stage = disc.parentNode;
    if (stage && stage.classList) stage.classList.add("is-spinning");
    try {
      await sleep(WHEEL_SPIN_MS);
    } finally {
      if (stage && stage.classList) stage.classList.remove("is-spinning");
    }
  }

  /** Once the landed prize has glowed, a redraw shows the plain wheel again instead of lighting it anew. */
  function forgetWheelWin(prizeId) {
    root.setTimeout(() => {
      const wheel = resource("wheel");
      if (!wheel.data || wheel.data.last_prize_id !== prizeId) return;
      state.resources.wheel = { ...wheel, data: { ...wheel.data, last_prize_id: null } };
    }, WHEEL_GLOW_MS);
  }

  /** The server picks the spin's key and the prize, so a double tap, or the bot at the same time, spins once. */
  async function spinWheel(trigger) {
    await guarded("wheel-spin", trigger, async () => {
      try {
        const res = await core.api("/api/mini/club/wheel/spin", { method: "POST", body: {} });
        const prizeId = res.result && res.result.prize_id;
        await turnWheelTo(prizeId);
        // The redrawn wheel lights up the prize it landed on, for the length of its glow.
        state.resources.wheel = { status: "ready", data: { ...(resource("wheel").data || {}), wheel: res.wheel, last_prize_id: prizeId } };
        invalidate("club");
        invalidate("gifts");
        state.clubHistory = null;
        const won = !!(res.result && res.result.won);
        core.haptic(won ? "ok" : "err");
        // The wheel is redrawn first and the popup opened in the same task, so the page under the popup's
        // glass is settled before its first frame, and the landed slice glows only once it is closed.
        renderView();
        showWheelResult(res.result, res.wheel, won);
        forgetWheelWin(prizeId);
        // The fresh summary waits for the popup's entrance, so its request never lands mid-animation.
        root.setTimeout(() => reloadMe().catch(() => {}), POP_SETTLE_MS);
      } catch (err) {
        invalidate("wheel");
        core.toast(err.message, "err");
        renderView();
      }
    });
  }

  /* ---------- a won gift, settled inside the result popup ---------- */

  const WHEEL_GIFT_SERVICES = new Set(["traffic_gb", "time_days"]);
  const WHEEL_GIFT_UNKNOWN = "نتیجه مشخص نشد؛ وضعیت هدیه را در «هدیه‌های من» در صفحهٔ باشگاه ببینید.";

  function wheelGiftState(result) {
    if (!result || !result.gift_id) return null;
    return { status: WHEEL_GIFT_SERVICES.has(result.prize_type) ? "loading" : "ready", services: [], picked: 0, message: "", error: "" };
  }

  function showWheelResult(result, wheel, won) {
    const gift = wheelGiftState(result);
    const seq = openSheet("wheel-result", "نتیجه چرخ شانس", R.wheelResultHtml(result, wheel, gift), { pop: won ? "won" : "lost" });
    state.wheelResult = gift ? { seq, result, wheel, gift } : null;
    if (gift && gift.status === "loading") loadWheelGiftServices(state.wheelResult);
  }

  /** The popup's gift state, only while its own popup is still the open sheet. */
  function liveWheelResult(current) {
    const wr = current || state.wheelResult;
    return wr && wr === state.wheelResult && wr.seq === state.sheetSeq && state.sheet ? wr : null;
  }

  /** The prize was shown already: its mark stands still and a long list of services keeps its place. */
  function redrawWheelResult(wr) {
    const list = doc.querySelector(".result-gift-list");
    const at = list ? list.scrollTop : 0;
    els.sheet.classList.add("is-still");
    setSheetBody(wr.seq, R.wheelResultHtml(wr.result, wr.wheel, wr.gift));
    const redrawn = at && doc.querySelector(".result-gift-list");
    if (redrawn) redrawn.scrollTop = at;
  }

  async function loadWheelGiftServices(wr) {
    const res = await core.api(`/api/mini/gifts/${Number(wr.result.gift_id)}/services`).catch(() => null);
    if (!liveWheelResult(wr)) return;
    const services = res && Array.isArray(res.services) ? res.services : [];
    wr.gift.status = res ? "ready" : "error";
    wr.gift.services = services;
    // One service is the only answer; it starts picked, and «اعمال» still waits for a tap.
    wr.gift.picked = services.length === 1 ? Number(services[0].id) || 0 : 0;
    redrawWheelResult(wr);
  }

  function pickWheelGiftService(serviceId) {
    const wr = liveWheelResult();
    if (!wr || !wr.gift.services.some((s) => Number(s.id) === serviceId)) return;
    wr.gift.picked = serviceId;
    wr.gift.error = "";
    core.haptic("select");
    redrawWheelResult(wr);
  }

  /** One request per tap and no automatic retry; a lost answer is never sent again from the popup. */
  async function settleWheelGift(trigger, path, body) {
    const wr = liveWheelResult();
    if (!wr) return;
    await guarded("wheel-gift", trigger, async () => {
      let res = null;
      try {
        res = await core.api(`/api/mini/gifts/${Number(wr.result.gift_id)}/${path}`, { method: "POST", body });
      } catch (err) {
        if (err.status === 0) Object.assign(wr.gift, { status: "unknown", message: WHEEL_GIFT_UNKNOWN });
        else wr.gift.error = err.message;
        core.haptic("err");
      }
      if (res) {
        Object.assign(wr.gift, { status: res.review ? "review" : "applied", message: res.message || "انجام شد", error: "" });
        core.haptic(res.review ? "select" : "success");
      }
      invalidate("gifts");
      if (liveWheelResult(wr)) redrawWheelResult(wr);
      if (res && !res.review) await refreshAfterChange();
    });
  }

  function applyWheelGift(trigger) {
    const wr = liveWheelResult();
    if (!wr || !wr.gift.picked) return;
    return settleWheelGift(trigger, "apply", { service_id: wr.gift.picked });
  }

  function shareInvite() {
    const club = clubData();
    const link = club && core.safeUrl(club.referral && club.referral.link);
    const shop = String((state.me && state.me.brand && state.me.brand.name) || "").trim();
    const text = (shop ? `من از «${shop}» سرویس می‌گیرم. ` : "") + "با لینک من عضو شوید؛ هر دو امتیاز می‌گیریم.";
    const url = "https://t.me/share/url?url=" + encodeURIComponent(link) + "&text=" + encodeURIComponent(text);
    if (!link || !core.openTelegramLink(url)) {
      core.toast("لینک دعوت در دسترس نیست", "err");
    }
  }

  function resetClub() {
    invalidate("club");
    state.clubHistory = null;
  }

  async function loadMoreClubHistory(trigger) {
    const history = state.clubHistory;
    const last = history && history.items[history.items.length - 1];
    if (!last) return;
    await guarded("club-history", trigger, async () => {
      try {
        const res = await core.api("/api/mini/club/history?before=" + Number(last.id));
        if (state.clubHistory !== history) return;
        history.items = history.items.concat(res.items || []);
        history.hasMore = !!res.has_more;
        if (state.view === "club") renderView();
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  async function chooseReward(id, trigger) {
    const reward = findReward(id);
    if (!reward || !reward.affordable) return;
    if (reward.needs_service) {
      openSheet("reward", reward.name, R.rewardServicePickerHtml(reward, clubData().services));
      return;
    }
    const ok = await core.confirmAction(`«${reward.name}» (${R.rewardValueText(reward)}) با ${core.num(reward.cost)} امتیاز دریافت شود؟`);
    if (ok) await redeemReward(reward, null, trigger);
  }

  /** One request per tap and no automatic retry: a lost answer is settled by reading the club again. */
  async function redeemReward(reward, serviceId, trigger) {
    await guarded("redeem-reward", trigger, async () => {
      let res = null;
      try {
        res = await core.api(`/api/mini/club/rewards/${Number(reward.id)}/redeem`, {
          method: "POST", body: serviceId ? { service_id: serviceId } : {},
        });
      } catch (err) {
        core.toast(err.status === 0 ? "نتیجه مشخص نشد؛ امتیاز و جوایز دوباره خوانده شد." : err.message, "err");
      }
      closeSheet();
      resetClub();
      invalidate("gifts");
      if (res) {
        core.haptic("success");
        core.toast(res.message || "جایزه دریافت شد");
        if (res.discount_code) openSheet("reward-code", "کد تخفیف شما", R.rewardCodeHtml(res.discount_code, reward.type === "discount_percent" ? reward.value : 0));
      }
      if (!res || reward.type === "wallet_credit" || reward.needs_service) await refreshAfterChange();
      if (state.view === "club") renderView();
    });
  }

  /* ---------- invite gifts of volume or days ---------- */

  async function chooseGiftService(id, trigger) {
    await guarded("gift-services", trigger, async () => {
      let res;
      try {
        res = await core.api(`/api/mini/gifts/${Number(id)}/services`);
      } catch (err) {
        invalidate("gifts");
        core.toast(err.message, "err");
        if (state.view === "club") renderView();
        return;
      }
      openSheet("gift", "هدیهٔ " + core.faDigits(res.gift.label), R.giftServicePickerHtml(res.gift, res.services));
    });
  }

  /** One request per tap and no automatic retry: an unknown result is settled by reading the gifts again. */
  async function applyGift(id, serviceId, trigger) {
    const ok = await core.confirmAction("هدیه روی این سرویس اعمال شود؟ بعد از اعمال جابه‌جا نمی‌شود.");
    if (!ok) return;
    await guarded("gift-apply", trigger, async () => {
      let res = null;
      try {
        res = await core.api(`/api/mini/gifts/${Number(id)}/apply`, { method: "POST", body: { service_id: serviceId } });
      } catch (err) {
        core.toast(err.status === 0 ? "نتیجه مشخص نشد؛ هدیه‌ها دوباره خوانده شد." : err.message, "err");
      }
      closeSheet();
      invalidate("gifts");
      if (res) {
        core.haptic(res.review ? "select" : "success");
        core.toast(res.message || "انجام شد");
        if (!res.review) await refreshAfterChange();
      }
      if (state.view === "club") renderView();
    });
  }

  /** One request per tap and no automatic retry: the service is created at most once by the server. */
  async function claimGift(id, trigger) {
    if (!id) return;
    const ok = await core.confirmAction("یک سرویس تازه از پلن این هدیه برایتان ساخته شود؟");
    if (!ok) return;
    await guarded("gift-claim", trigger, async () => {
      let res = null;
      try {
        res = await core.api(`/api/mini/gifts/${Number(id)}/claim`, { method: "POST", body: {} });
      } catch (err) {
        core.toast(err.status === 0 ? "نتیجه مشخص نشد؛ هدیه‌ها دوباره خوانده شد." : err.message, "err");
      }
      invalidate("gifts");
      if (res) {
        core.haptic(res.review ? "select" : "success");
        core.toast(res.message || "انجام شد");
        if (!res.review) await refreshAfterChange();
      }
      if (state.view === "club") renderView();
    });
  }

  /* ---------- discount and gift codes ---------- */

  const PAY_UNKNOWN_OUTCOME = "نتیجهٔ پرداخت مشخص نشد. دوباره «پرداخت» را بزنید؛ مبلغ فقط یک بار کسر می‌شود.";

  async function applyDiscount(form) {
    const plan = selectedPlan();
    const code = textField(form, "code");
    if (!plan || !commerce()) return;
    if (!code) {
      core.toast("کد تخفیف را بنویسید", "err");
      return;
    }
    await guarded("discount", form.querySelector("button[type=submit]"), async () => {
      try {
        const res = await core.api("/api/mini/checkout", { method: "POST", body: { plan_id: plan.id, price: plan.price, code } });
        state.checkout = { ...res.checkout, planId: plan.id };
        core.haptic("ok");
        closeSheet();
        renderCheckout();
      } catch (err) {
        core.toast(err.message, "err");
      }
    });
  }

  /** Release an unpaid discounted order (best effort; stale ones are also cleaned up on the server). */
  function dropCheckout() {
    const checkout = state.checkout;
    state.checkout = null;
    if (!checkout) return;
    core.api(`/api/mini/checkout/${checkout.order_id}/cancel`, { method: "POST", body: {} }).catch(() => {});
  }

  async function payCheckout(trigger) {
    const checkout = state.checkout;
    if (!checkout || !commerce()) return;
    const serviceName = serviceNameForPurchase();
    if (serviceName === null) return;
    // The discounted summary card is the renew-style confirm surface; no native dialog.
    await guarded("checkout-pay", trigger, async () => {
      try {
        const body = { service_name: serviceName };
        const res = await core.api(`/api/mini/checkout/${checkout.order_id}/pay`, { method: "POST", body });
        state.checkout = null;
        if (R.isCustomKey(checkout.planId)) state.custom = null;
        state.serviceName = "";
        await afterPurchase(res.message || "خرید انجام شد", { view: "services" });
      } catch (err) {
        // Paying the same order again is safe: the server never debits it twice.
        core.toast(err.status === 0 ? PAY_UNKNOWN_OUTCOME : err.message, "err");
      }
    });
  }

  async function cancelCheckout(trigger) {
    const checkout = state.checkout;
    if (!checkout) return;
    await guarded("checkout-cancel", trigger, async () => {
      try {
        await core.api(`/api/mini/checkout/${checkout.order_id}/cancel`, { method: "POST", body: {} });
      } catch (err) {
        if (err.status !== 0) core.toast(err.message, "err");
      }
      state.checkout = null;
      renderCheckout();
    });
  }

  async function redeemGift(form) {
    const code = textField(form, "code");
    if (!code) {
      core.toast("کد هدیه را بنویسید", "err");
      return;
    }
    await guarded("gift", form.querySelector("button[type=submit]"), async () => {
      try {
        const res = await core.api("/api/mini/wallet/redeem", { method: "POST", body: { code } });
        core.toast(`${res.message || "کیف پول شارژ شد"}: ${core.money(res.amount)}`);
        closeSheet();
      } catch (err) {
        core.toast(err.status === 0 ? "نتیجه مشخص نشد؛ موجودی دوباره خوانده شد." : err.message, "err");
        if (err.status !== 0) return;
      }
      await refreshAfterChange();
      renderView();
    });
  }

  async function refreshAfterChange() {
    invalidateCommerce();
    try {
      await reloadMe();
    } catch (err) {
      core.toast(err.message, "err");
    }
  }

  async function afterPurchase(message, target) {
    core.toast(message);
    await showFreshState(target);
  }

  /** After a purchase, or a lost response that may have charged the wallet: never auto-retry. */
  async function showFreshState(target) {
    await refreshAfterChange();
    if (target.serviceId) go("service", { serviceId: target.serviceId });
    else go(target.view);
  }

  /* ---------- event wiring ---------- */

  function openPanelPath(path) {
    const p = core.safePanelPath(path);
    if (!p) return;
    const ops = state.resources.ops;
    const base = (ops && ops.status === "ready" && ops.data.panel_base) || state.me.panel_base || "";
    core.openExternal(String(base).replace(/\/+$/, "") + p);
  }

  function retryCurrentView() {
    if (state.view === "services") {
      state.services = null;
    } else if (state.view === "service") {
      state.details.delete(state.serviceId);
    } else if (state.view === "ticket") {
      state.tickets.delete(state.ticketId);
    } else if (state.view === "orders" || state.view === "servers") {
      state[state.view] = null;
    } else if (state.view === "desk-ticket") {
      state.deskTicket = null;
    } else {
      if (state.desk && state.desk.status === "error") state.desk = null;
      for (const name of Object.keys(state.resources)) {
        if (state.resources[name].status === "error") invalidate(name);
      }
    }
    renderView();
  }

  // The staff's customers and money (staff-desk.js) draw on this page and this window.
  const desk = root.PGMini.createStaffDesk({
    doc, state, go, guarded, openSheet, setSheetBody, closeSheet, render: renderView,
    ops: () => (state.resources.ops && state.resources.ops.status === "ready" ? state.resources.ops.data : null),
    changed: () => {
      // The page keeps the counts it shows until the new ones land.
      const shown = state.resources.ops;
      invalidate("ops");
      ensure("ops");
      if (shown && shown.status === "ready") state.resources.ops = shown;
      renderView();
    },
  });

  const ACTIONS = {
    goto: (el) => {
      // A tab tap gets the same light tick as other selections.
      if (el.classList && el.classList.contains && el.classList.contains("nav-btn")) core.haptic("select");
      go(el.getAttribute("data-view"));
    },
    "open-service": (el) => go("service", { serviceId: intAttr(el, "data-id") }),
    "refresh-service": (el) => refreshService(intAttr(el, "data-id"), el),
    "copy-link": (el) => copyLink(intAttr(el, "data-id"), el),
    "open-link": (el) => openLink(intAttr(el, "data-id")),
    "show-qr": (el) => showQr(intAttr(el, "data-id")),
    renew: (el) => showRenew(intAttr(el, "data-id")),
    "renew-category": (el) => showRenewCategory(intAttr(el, "data-id"), el.getAttribute("data-cat")),
    "renew-groups": (el) => showRenewGroups(intAttr(el, "data-id")),
    "preview-renew": (el) => previewRenew(intAttr(el, "data-id"), intAttr(el, "data-plan")),
    "plan-change": (el) => showPlanChange(intAttr(el, "data-id")),
    "plan-change-pick": (el) => pickPlanChange(intAttr(el, "data-id"), intAttr(el, "data-plan")),
    "confirm-plan-change": (el) => confirmPlanChange(intAttr(el, "data-id"), intAttr(el, "data-plan"), el.getAttribute("data-way"), el),
    "confirm-renew": (el) => confirmRenew(intAttr(el, "data-id"), intAttr(el, "data-plan"), el),
    addons: (el) => showAddons(intAttr(el, "data-id"), el.getAttribute("data-kind")),
    "preview-addon": (el) => previewAddon(intAttr(el, "data-id"), intAttr(el, "data-pack")),
    "confirm-addon": (el) => confirmAddon(intAttr(el, "data-id"), intAttr(el, "data-pack"), el),
    automation: (el) => showAutomation(intAttr(el, "data-id")),
    reservation: (el) => showReservation(intAttr(el, "data-id")),
    "reservation-pick": (el) => pickReservation(intAttr(el, "data-id"), intAttr(el, "data-plan")),
    cancellation: (el) => showCancellation(intAttr(el, "data-id")),
    "link-reset": (el) => showLinkReset(intAttr(el, "data-id")),
    emergency: (el) => showEmergency(intAttr(el, "data-id")),
    buy: (el) => showBuyConfirm(intAttr(el, "data-id")),
    "confirm-buy": (el) => confirmBuy(intAttr(el, "data-id"), el),
    "buy-free": (el) => buyFree(intAttr(el, "data-id"), el),
    "random-service-name": () => fillRandomServiceName(),
    "res-pack-buy": (el) => buyResellerPack(intAttr(el, "data-pack"), el),
    "res-extra-buy": (el) => buyResellerExtra(el.getAttribute("data-kind"), intAttr(el, "data-amount"), el),
    "res-next-cancel": (el) => cancelNextPackage(el),
    "res-plans": () => showResellerPlans(),
    "res-plan-pick": (el) => pickResellerPlan(intAttr(el, "data-plan")),
    "res-plan-confirm": (el) => confirmResellerPlan(intAttr(el, "data-plan"), el.getAttribute("data-way"), el),
    "res-usage": () => showResellerUsage(),
    "res-cap": () => showUsageCap(),
    "res-cap-set": (el) => saveUsageCap(intAttr(el, "data-gb"), el),
    "res-cap-off": (el) => saveUsageCap(null, el),
    "res-renew": (el) => renewResellerPackage(el),
    "open-panel": (el) => openPanelPath(el.getAttribute("data-path")),
    "services-more": () => loadServices(false),
    "orders-more": () => loadPage("orders", false),
    "servers-more": () => loadPage("servers", false),
    "staff-work": () => showWaitingWork(),
    "plan-tab": (el) => openPlanTab(el.getAttribute("data-tab")),
    "discount-open": () => openSheet("discount", "کد تخفیف", R.discountFormHtml()),
    "desk-filter": () => openDeskFilter(),
    "desk-tab": (el) => switchDeskTab(el.getAttribute("data-id")),
    "desk-more": () => loadPage("desk", false),
    "open-desk-ticket": (el) => go("desk-ticket", { ticketId: intAttr(el, "data-id") }),
    "desk-refresh": (el) => loadDeskTicket(intAttr(el, "data-id")),
    "desk-canned": (el) => fillCannedReply(el, Number(el.getAttribute("data-index"))),
    "desk-close": (el) => closeDeskTicket(intAttr(el, "data-id"), el),
    "wheel-spin": (el) => spinWheel(el),
    // «دوباره بچرخان» in the result popup: close it, then spin the wheel behind it.
    "wheel-gift-pick": (el) => pickWheelGiftService(intAttr(el, "data-service")),
    "wheel-gift-apply": (el) => applyWheelGift(el),
    "wheel-gift-claim": (el) => settleWheelGift(el, "claim", {}),
    "wheel-spin-again": (el) => {
      closeSheet();
      spinWheel(el);
    },
    "service-name": (el) => showServiceName(intAttr(el, "data-id")),
    "service-name-clear": (el) => {
      const form = el.closest && el.closest("form");
      if (!form) return;
      form.elements.name.value = "";
      saveServiceName(form);
    },
    "service-alerts": (el) => toggleServiceAlerts(intAttr(el, "data-id"), el),
    "service-freeze": (el) => showFreeze(intAttr(el, "data-id")),
    "service-resume": (el) => resumeService(intAttr(el, "data-id"), el),
    "service-transfer": (el) => showTransfer(intAttr(el, "data-id")),
    "service-transfer-make": (el) => makeTransfer(intAttr(el, "data-id"), el),
    "service-transfer-cancel": (el) => cancelTransfer(intAttr(el, "data-id"), el),
    "transfer-copy": (el) => copyTransferLink(intAttr(el, "data-id"), el),
    "transfer-share": (el) => shareTransferLink(intAttr(el, "data-id")),
    "service-import": () => showServiceImport(),
    "activity-more": () => {
      state.activityLimit = ACTIVITY_MORE;
      invalidate("activity");
      renderView();
    },
    "close-sheet": () => leaveSheet(),
    back: () => onTelegramBack(),
    topup: () => openTopup(),
    "topup-receipt": (el) => openReceiptSheet(intAttr(el, "data-id"), el.getAttribute("data-mode")),
    "open-topup-link": () => openTopupLink(),
    "atlas-receipt": () => {
      const url = state.topupCurrent && state.topupCurrent.atlas_receipt_url;
      if (url) core.openTelegramLink(url);
    },
    "check-topup": (el) => checkTopup(intAttr(el, "data-id"), el),
    "copy-value": (el) => copyValue(el),
    guides: (el) => showGuides(intAttr(el, "data-id")),
    "open-guide": (el) => openGuide(el.getAttribute("data-guide"), intAttr(el, "data-id")),
    "open-guide-link": (el) => openGuideLink(el.getAttribute("data-guide"), Number(el.getAttribute("data-index"))),
    "send-guide": (el) => sendGuide(el.getAttribute("data-guide"), el),
    "share-invite": () => shareInvite(),
    "redeem-reward": (el) => chooseReward(intAttr(el, "data-id"), el),
    "redeem-reward-service": (el) => {
      const reward = findReward(intAttr(el, "data-id"));
      const serviceId = intAttr(el, "data-service");
      if (reward && serviceId) redeemReward(reward, serviceId, el);
    },
    "club-history-more": (el) => loadMoreClubHistory(el),
    "use-gift": (el) => chooseGiftService(intAttr(el, "data-id"), el),
    "claim-gift": (el) => claimGift(intAttr(el, "data-id"), el),
    "apply-gift": (el) => {
      const id = intAttr(el, "data-id");
      const serviceId = intAttr(el, "data-service");
      if (id && serviceId) applyGift(id, serviceId, el);
    },
    "checkout-pay": (el) => payCheckout(el),
    "checkout-cancel": (el) => cancelCheckout(el),
    "custom-step": (el) => stepCustom(el),
    "custom-free": (el) => takeCustomFree(el),
    "gift-code": () => openSheet("gift", "کد هدیه", R.giftFormHtml()),
    "ticket-new": () => openSheet("ticket-new", "تیکت جدید", R.ticketNewFormHtml((resource("support") || {}).data)),
    "open-ticket": (el) => go("ticket", { ticketId: intAttr(el, "data-id") }),
    "refresh-ticket": (el) => loadTicket(intAttr(el, "data-id")),
    "ticket-close": (el) => closeTicket(intAttr(el, "data-id"), el),
    "open-contact": (el) => openContact(Number(el.getAttribute("data-index"))),
    retry: () => retryCurrentView(),
    ...desk.actions,
  };

  function onClick(event) {
    const el = event.target.closest("[data-action]");
    if (!el || el.disabled) return;
    const name = el.getAttribute("data-action");
    if (!Object.prototype.hasOwnProperty.call(ACTIONS, name) || el.matches("input[data-action=select-plan]")) return;
    const action = ACTIONS[name];
    event.preventDefault();
    action(el, event);
  }

  /** Keep the chips and the typed amount in step, so the screen shows the amount that is sent. */
  function syncTopupAmount(el) {
    const form = el.form;
    if (!form) return;
    if (el.name === "preset" && el.value !== "custom") {
      form.elements.custom_amount.value = "";
      return;
    }
    if (el.name !== "custom_amount" || !String(el.value || "").trim()) return;
    const chip = form.querySelector("input[name=preset][value=custom]");
    if (chip) chip.checked = true;
  }

  function onChange(event) {
    const el = event.target;
    // A chosen file is announced by "change"; not every phone sends "input" for it.
    const picked = el.getAttribute && el.getAttribute("data-input");
    if (picked && Object.prototype.hasOwnProperty.call(desk.files, picked)) {
      desk.files[picked](el);
      return;
    }
    if (el.matches && el.matches(".topup-form input[name=preset]")) {
      syncTopupAmount(el);
      return;
    }
    if (el.matches && el.matches("[data-input=receipt-file]")) {
      const label = el.closest(".file-field").querySelector(".file-field-label");
      const file = el.files && el.files[0];
      // textContent: the file name is user data.
      if (label) label.textContent = file ? "تصویر انتخاب‌شده: " + file.name : "انتخاب تصویر رسید";
      return;
    }
    if (el.matches && el.matches("[data-input=custom-size]")) {
      settleCustomSize(el);
      return;
    }
    if (!el.matches || !el.matches("input[data-action=select-plan]")) return;
    const planId = el.getAttribute("data-id");
    state.selectedPlanId = R.isCustomKey(planId) ? planId : intAttr(el, "data-id");
    core.haptic("select");
    doc.querySelectorAll(".plan-card").forEach((label) => {
      label.classList.toggle("is-selected", label.contains(el));
    });
    dropCheckout();
    renderCheckout();
  }

  const FORMS = { "service-name": saveServiceName, "service-freeze": startFreeze, "service-import": importService,
    "res-cap": (form) => saveUsageCap(core.parseAmount(textField(form, "gb")), form.querySelector("button[type=submit]")),
    automation: saveAutomation, "reservation-code": quoteReservation, reservation: submitReservation, "reservation-cancel": submitReservationCancel, cancellation: submitCancellation, "link-reset": submitLinkReset, emergency: submitEmergency, topup: startTopup, receipt: uploadReceipt,
    "ticket-new": submitNewTicket, "ticket-reply": submitTicketReply, "desk-reply": submitDeskReply, discount: applyDiscount, gift: redeemGift,
    "custom-plan": submitCustomPlan, ...desk.forms };

  function formHandler(form) {
    const kind = form.getAttribute && form.getAttribute("data-form");
    return Object.prototype.hasOwnProperty.call(FORMS, kind) ? FORMS[kind] : null;
  }

  function submitForm(form) {
    const handler = formHandler(form);
    return handler ? handler(form) : null;
  }

  function onSubmit(event) {
    const form = event.target;
    if (!formHandler(form)) return;
    event.preventDefault();
    submitForm(form);
  }

  function onInput(event) {
    const el = event.target;
    const kind = el.getAttribute && el.getAttribute("data-input");
    if (kind && Object.prototype.hasOwnProperty.call(desk.inputs, kind)) {
      desk.inputs[kind](el);
      return;
    }
    if (el.matches && el.matches("[data-input=service-name]")) {
      state.serviceName = String(el.value || "");
      return;
    }
    if (el.matches && el.matches("[data-input=topup-custom]")) {
      syncTopupAmount(el);
      return;
    }
    if (el.matches && el.matches("[data-input=custom-size]")) {
      typeCustomSize(el);
      return;
    }
    if (!el.matches || !el.matches("[data-input=service-search]")) return;
    root.clearTimeout(state.searchTimer);
    state.searchTimer = root.setTimeout(() => {
      const q = String(el.value || "").trim().slice(0, 64);
      if (state.services && state.services.q === q) return;
      state.services = { items: [], next: null, q, status: "loading", seq: (state.services && state.services.seq) || 0 };
      loadServices(true);
    }, SEARCH_DEBOUNCE_MS);
  }

  /** A saved photo that is gone leaves the shop's name alone. */
  function onImageError(event) {
    const el = event.target;
    if (el && el.matches && el.matches("img[data-brand-logo]")) el.remove();
  }

  function bindEvents() {
    // Image errors do not bubble, so this listens in the capture phase.
    doc.addEventListener("error", onImageError, true);
    doc.addEventListener("click", onClick);
    doc.addEventListener("change", onChange);
    doc.addEventListener("submit", onSubmit);
    doc.addEventListener("input", onInput);
    els.sheet.addEventListener("keydown", (event) => {
      if (event.key === "Escape") leaveSheet();
    });
    root.addEventListener("hashchange", () => {
      if (!state.me) return;
      const route = hashRoute();
      if (route.view !== state.view || (route.serviceId || null) !== state.serviceId
        || (route.ticketId || null) !== state.ticketId) go(route.view, route);
    });
  }

  /* ---------- boot ---------- */

  function sleep(ms) {
    return new Promise((resolve) => root.setTimeout(resolve, ms));
  }

  async function waitForInitData(maxAttempts) {
    for (let i = 0; i < maxAttempts; i++) {
      if (core.getInitData()) return true;
      await sleep(40 * (i + 1));
    }
    return !!core.getInitData();
  }

  // Reasons a retry with the same Telegram sign-in cannot fix: only reopening the Mini App can.
  const REOPEN_CODES = new Set(["expired", "bad_signature", "no_init_data"]);

  function bootErrorText(err) {
    if (!core.getInitData() && core.sdkFailed()) {
      return "اتصال به تلگرام برقرار نشد. اگر فقط از پروکسی داخل تلگرام استفاده می‌کنید، "
        + "VPN سیستم را روشن کنید و مینی‌اپ را دوباره باز کنید.";
    }
    if (!core.getInitData()) {
      return "مینی‌اپ را از دکمهٔ «Open» کنار چت یا دکمهٔ داخل ربات باز کنید.";
    }
    // The server's own Persian reason (shop switched off, not started, not a customer…).
    return (err && err.message) || "بارگذاری مینی‌اپ ناموفق بود.";
  }

  function needsReopen(err) {
    return !!err && (REOPEN_CODES.has(err.code) || (err.status === 401 && !err.code));
  }

  function showBootError(err) {
    els.nav.innerHTML = "";
    state.nav = { key: "", active: null };
    if (core.outsideTelegram()) {
      els.root.innerHTML = O.outsideTelegramHtml(core.botUsername(), core.sdkFailed());
      return;
    }
    const reopen = needsReopen(err);
    const code = err && err.code ? err.code : "";
    els.root.innerHTML = R.errorHtml(bootErrorText(err), reopen ? "close-app" : "reload", {
      label: reopen ? "بستن مینی‌اپ" : "",
      code,
    });
  }

  /** A 401 after launch: the session ended under an open screen; show how to reopen. */
  function onAuthLost(err) {
    if (!state.me) return;
    closeSheet();
    // Without /me no screen redraws over the notice; reopening the app boots afresh.
    state.me = null;
    showBootError(err);
  }

  /** Telegram's theme, back button and expand, whenever the SDK is there (now or later). */
  function connectTelegram() {
    core.initTelegram();
    bindTelegramBackButton();
    syncTelegramBackButton();
  }

  /**
   * ``afterOnboarding``: the server just said every onboarding step is done. If /me still
   * reports one, the error is shown instead of going round again.
   */
  async function boot(afterOnboarding) {
    els.root.innerHTML = R.loadingHtml(3);
    try {
      if (await core.whenTelegram(SDK_WAIT_MS)) connectTelegram();
      else if (root.PGMiniLaunch) Promise.resolve(root.PGMiniLaunch.sdk).then((ok) => ok && connectTelegram(), () => {});
      await waitForInitData(6);
      if (!core.getInitData()) throw new core.ApiError("no initData", 401);
      applyMe(await core.api("/api/mini/me"));
      state.onboarding = null;
      const route = hashRoute();
      go(route.view, route);
      core.requestWriteAccessOnce();
    } catch (err) {
      if (core.isGateError(err) && afterOnboarding !== true) showOnboarding();
      else showBootError(err);
    }
    syncTelegramBackButton();
  }

  /* ---------- onboarding: referral code, required channels, entry terms ---------- */

  function renderOnboarding(error) {
    els.nav.innerHTML = "";
    els.nav.hidden = true;
    state.nav = { key: "", active: null };
    els.root.innerHTML = O.stepHtml(state.onboarding, error, state.onboardingCode);
  }

  /** Show the step the server reports; any other answer means every step is done. */
  function applyOnboarding(step) {
    if (!O.isStep(step)) {
      state.onboarding = null;
      boot(true);
      return;
    }
    state.onboarding = step;
    renderOnboarding("");
  }

  async function showOnboarding() {
    closeSheet();
    state.me = null;
    els.root.innerHTML = R.loadingHtml(3);
    try {
      applyOnboarding(await core.api("/api/mini/onboarding"));
    } catch (err) {
      showBootError(err);
    }
    syncTelegramBackButton();
  }

  /** A step's action, sent once per tap; a refusal is shown on the same step to try again. */
  function sendOnboarding(path, body, button) {
    return guarded("onboarding", button, async () => {
      let step;
      try {
        step = await core.api(path, { method: "POST", body: body || {} });
      } catch (err) {
        // 401 (session lost) and a new gate are handled by the API client's own handlers.
        if (err.status === 401 || core.isGateError(err)) return;
        core.haptic("err");
        renderOnboarding(err.message);
        return;
      }
      core.haptic("ok");
      applyOnboarding(step);
    });
  }

  /** A gate hit after launch (e.g. the person left a required channel): show that step. */
  function onGate() {
    if (state.me) showOnboarding();
  }

  ACTIONS["onboarding-channel"] = (el) => {
    const url = O.channelUrl(state.onboarding, el.getAttribute("data-index"));
    if (!url || !core.openTelegramLink(url)) core.toast("لینک کانال معتبر نیست", "err");
  };
  ACTIONS["onboarding-join-check"] = (el) => sendOnboarding("/api/mini/onboarding/join-check", {}, el);
  ACTIONS["onboarding-terms"] = (el) => sendOnboarding("/api/mini/onboarding/terms", {}, el);
  FORMS["onboarding-referral"] = (form) => {
    state.onboardingCode = textField(form, "code").slice(0, 64);
    if (!state.onboardingCode) return renderOnboarding("کد معرف را وارد کنید.");
    return sendOnboarding("/api/mini/onboarding/referral", { code: state.onboardingCode }, form.querySelector("button[type=submit]"));
  };

  ACTIONS.reload = () => boot();
  ACTIONS["add-home-screen"] = () => {
    state.homeScreenAsked = core.addToHomeScreen();
    if (!state.homeScreenAsked) core.toast("این نسخهٔ تلگرام افزودن به صفحهٔ اصلی را پشتیبانی نمی‌کند", "err");
  };

  /** The account tab shows the shortcut row only while Telegram can still add one. */
  function onHomeScreenChange(status) {
    if (status === "added" && state.homeScreenAsked) {
      state.homeScreenAsked = false;
      core.toast("به صفحهٔ اصلی اضافه شد");
    }
    if (state.me && state.view === "account") renderView();
  }
  ACTIONS["close-app"] = () => {
    if (!core.closeApp()) core.toast("مینی‌اپ را ببندید و دوباره از دکمهٔ «Open» باز کنید.");
  };

  /** Re-read /me in the background; the home badges follow it. */
  function refreshBadges() {
    reloadMe().then(() => { if (state.view === homeViewId()) renderView(); }).catch(() => {});
  }

  /** Pull to refresh: drop every cached screen and read /me again, then redraw this screen. */
  async function refreshScreen() {
    invalidateCommerce();
    for (const name of Object.keys(state.resources)) invalidate(name);
    state.tickets.clear();
    state.clubHistory = null;
    state.orders = null;
    state.servers = null;
    state.desk = null;
    state.deskTicket = null;
    desk.reset();
    try {
      await reloadMe();
      core.haptic("ok");
    } catch (err) {
      core.toast(err.message, "err");
    }
    renderView();
  }

  function attachPullToRefresh() {
    const indicator = doc.getElementById("ptr");
    if (!root.PGMini.pull || !indicator || !indicator.style) return;
    root.PGMini.pull.attach({
      doc, indicator, onRefresh: refreshScreen,
      canStart: () => !!state.me && !state.sheet,
    });
  }

  // The strips that split a whole screen; a strip inside a window or a page only answers a tap.
  const SWIPED_TABS = ["customers-tab", "finance-tab", "plan-tab"].map((action) => `.view > .seg > [data-action="${action}"]`).join();

  function attachTabSwipe() {
    if (!root.TabSwipe) return;
    root.TabSwipe.attach({
      area: doc.documentElement, ownDrag: ".seg, .view-head, .wheel-win, .pay-bar, .tabbar, .toast", canStart: () => !!state.me && !state.sheet,
      find() {
        const first = els.root.querySelector(SWIPED_TABS);
        if (!first) return null;
        const strip = first.parentElement;
        const tabs = Array.from(strip.children);
        return { page: strip.parentElement, strip, tabs, active: tabs.findIndex((tab) => tab.getAttribute("aria-pressed") === "true") };
      },
    });
  }

  function start() {
    els.root = doc.getElementById("root");
    els.nav = doc.getElementById("nav");
    els.sheet = doc.getElementById("sheet");
    els.sheetTitle = doc.getElementById("sheet-title");
    els.sheetBody = doc.getElementById("sheet-body");
    els.sheetClose = doc.getElementById("sheet-close");
    core.onAuthLost(onAuthLost);
    core.onGate(onGate);
    core.onHomeScreenChange(onHomeScreenChange);
    bindEvents();
    attachPullToRefresh();
    attachTabSwipe();
    boot();
  }

  root.PGMini.app = Object.freeze({ start, state, go, ACTIONS, submitForm, closeSheet, syncTelegramBackButton, refreshScreen });
  if (root.PGMini.autostart !== false) start();
})(typeof window === "object" ? window : globalThis);
