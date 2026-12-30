/* Mini App views as escaped HTML strings. Pure functions: no DOM, no network. */
(function (root) {
  "use strict";

  const core = root.PGMini.core;
  const { esc, num, money, faDigits } = core;
  const { icon, factIcon, badge, countHtml, figureHtml, moneyHtml, rowHtml, tileHtml, listHtml, groupHtml, toolHtml, tagsHtml, choicesHtml, countLineHtml,
    headHtml, headButtonHtml, tabsHtml, switchHtml, whoHtml, stateHtml, leftBarHtml, ringHtml, pickRowsHtml } = root.PGMini.rows;

  /** One choice out of a few, as chips on the page: a phone's own picker would leave the design. */
  function pickList(name, label, choices) {
    return `<div class="pick-list" role="radiogroup" aria-label="${esc(label)}">${choices.map((c) =>
      `<label class="chip"><input type="radio" name="${esc(name)}" value="${esc(c.value)}"${c.on ? " checked" : ""}><span>${esc(c.label)}</span></label>`).join("")}</div>`;
  }

  function isOnHoldStatus(status) {
    const s = String(status || "").toLowerCase().replace(/-/g, "_");
    return s === "on_hold" || s === "onhold";
  }

  // The one word for each state a service can be in, the same words as the panel's lists.
  const SERVICE_STATES = {
    active: ["فعال", "ok"], on_hold: ["شروع نشده", ""], disabled: ["خاموش", ""],
    expired: ["تمام شده", "danger"], limited: ["حجم تمام شد", "danger"],
  };
  const UNKNOWN_STATE = ["نامعلوم", "warn"];

  function isFrozen(s) {
    return !!(s.controls && s.controls.freeze_state && s.controls.freeze_state.frozen);
  }

  /** The state of a service as [word, tone]; "ok" is the usual state, which lists do not write. */
  function serviceState(s) {
    if (s.admin_hold) return ["غیرفعال توسط مدیریت", "danger"];
    if (s.is_cancelled) return ["لغوشده", ""];
    if (s.cancellation_pending) return ["در انتظار لغو", "warn"];
    if (isFrozen(s)) return ["متوقف", "warn"];
    const status = isOnHoldStatus(s.status) ? "on_hold" : String(s.status || "").toLowerCase();
    return SERVICE_STATES[status] || UNKNOWN_STATE;
  }

  /** The state of a service with its dot, for the staff's window of it. */
  function serviceStateHtml(s) {
    const [word, tone] = s.hold ? ["خاموش", "danger"] : serviceState(s);
    return stateHtml(word, tone);
  }

  function volumeTone(pct) {
    if (pct >= 90) return "danger";
    if (pct >= 75) return "warn";
    return "";
  }

  /** 0–100 as a whole number, or null when the panel did not report usage. */
  function clampPct(pct) {
    if (pct == null || pct === "" || !Number.isFinite(Number(pct))) return null;
    return Math.max(0, Math.min(100, Math.round(Number(pct))));
  }

  /* ---------- brand, notice and sections ---------- */

  const LOGO_PATH = /^\/media\/uploads\/[A-Za-z0-9_-]{1,96}\.jpg$/;

  /** The bot's saved profile photo; a shop without one shows its name alone. */
  function brandLogoHtml(b) {
    return LOGO_PATH.test(String(b.logo_url || "")) ? `<img class="brand-logo" src="${esc(b.logo_url)}" alt="" data-brand-logo="1">` : "";
  }

  /** Top of every home screen: the shop's name (and its own caption, when it wrote one) and its round buttons. */
  function brandHeaderHtml(brand, endHtml, startHtml) {
    const b = brand || {};
    return headHtml({ title: b.name || "مینی‌اپ", caption: String(b.tagline || "").trim(), logoHtml: brandLogoHtml(b), startHtml, endHtml });
  }

  function noticeBannerHtml(text) {
    const s = String(text || "").trim();
    if (!s) return "";
    return `<section class="card list-card" aria-label="اطلاعیهٔ فروشگاه"><div class="list-row has-tile">
      ${tileHtml("megaphone")}<span class="row-text pre-line">${esc(s)}</span></div></section>`;
  }

  /** What the panel reported, or "" when it reported nothing («—» on the wire): an unknown value is not written. */
  function known(value) {
    const text = String(value == null ? "" : value).trim();
    return text === "—" ? "" : text;
  }

  /** One sentence in the panel's tinted box, with a neutral capsule at its end when something can be done. */
  // A sentence longer than this would stand in a narrow column beside its button.
  const NOTE_LONG = 48;

  const noteLength = (text, buttonHtml) => (buttonHtml && String(text).length > NOTE_LONG ? " is-long" : "");

  function noteHtml(text, { danger, buttonHtml } = {}) {
    return `<div class="${danger ? "error-box" : "note"}${noteLength(text, buttonHtml)}" role="${danger ? "alert" : "status"}"><div class="note-text"><p>${esc(text)}</p></div>${buttonHtml || ""}</div>`;
  }

  function serviceErrorHtml(s) {
    if (!s.error) return "";
    return noteHtml(s.error_message || "اطلاعات سرویس نرسید.", { buttonHtml: toolHtml("دوباره", "refresh-service", { iconName: "refresh", attrs: { id: Number(s.id) || 0 } }) });
  }

  const DAYS_DANGER = 1;
  const DAYS_WARN = 3;
  const HOUR_MS = 60 * 60 * 1000;
  const NO_END = "بدون پایان";

  /** Colour for the days left: red on the last day, amber within three days. */
  function daysTone(days) {
    if (days == null || days === "" || !Number.isFinite(Number(days))) return "";
    if (Number(days) <= DAYS_DANGER) return "danger";
    return Number(days) <= DAYS_WARN ? "warn" : "";
  }

  /** The end of a service on its last day, in hours. */
  function lastDayText(iso, now) {
    const left = iso ? new Date(iso).getTime() - (Number(now) || Date.now()) : NaN;
    if (!Number.isFinite(left) || left <= 0 || left >= 24 * HOUR_MS) return "";
    return left < HOUR_MS ? `کمتر از ${num(1)} ساعت` : `${num(Math.floor(left / HOUR_MS))} ساعت`;
  }

  /**
   * The time a service has left as { text, days, tone }, or null when the panel did not say. Reads both a live row
   * (``expire_days``) and a home row (``days_left``).
   */
  function timeLeft(s) {
    const days = s.expire_days == null ? s.days_left : s.expire_days;
    if (days != null) {
      const text = lastDayText(s.expire_at || s.expires_at) || `${num(days)} روز`;
      return { text, days: Number(days), tone: isOnHoldStatus(s.status) ? "" : daysTone(days) };
    }
    if (isOnHoldStatus(s.status) || !known(s.expire_days_label || s.remaining_label)) return null;
    return { text: NO_END, days: null, tone: "" };
  }

  /** «۸ گیگ مانده از ۳۰», the words of the panel's customer list. */
  function volumeText(s) {
    const match = /^(\S+) از (\S+) (.+)$/.exec(faDigits(s.traffic_left_of || ""));
    if (match) return `${match[1]} ${match[3]} مانده از ${match[2]}`;
    const pct = clampPct(s.traffic_pct);
    if (!known(s.traffic)) return "";
    return pct == null ? "حجم نامحدود" : `${num(100 - pct)}٪ حجم مانده`;
  }

  /** The name the customer reads: their own label, else the panel username (left to right). */
  function serviceName(s) {
    const own = String((s && s.display_name) || "").trim();
    return own ? { title: own, dir: "auto" } : { title: (s && s.username) || "سرویس", dir: "ltr" };
  }

  /** One service in a list: its name, what needs saying and the volume left, and the time left at the end. */
  function serviceRowHtml(s) {
    const [word, tone] = serviceState(s);
    const time = timeLeft(s);
    const ended = s.is_cancelled || (time && time.days === 0) || /^(expired|limited)$/i.test(String(s.status || ""));
    const usual = tone === "ok";
    const volume = ended ? "" : volumeText(s);
    const lead = usual || ended ? "" : badge(word, tone);
    // A failed read hides the panel's figures, never a state we hold ourselves (held, waiting to be cancelled).
    const failed = badge(s.error_message || "اطلاعات سرویس دریافت نشد", "danger");
    const line = s.error ? [word === UNKNOWN_STATE[0] ? "" : lead, failed].filter(Boolean).join(" · ")
      : [lead, volume && `<span${volumeTone(s.traffic_pct) && usual ? ` class="is-${volumeTone(s.traffic_pct)}"` : ""}>${esc(volume)}</span>`].filter(Boolean).join(" · ");
    return rowHtml({
      ...serviceName(s), subHtml: line || (s.plan_name ? esc(s.plan_name) : ""),
      value: ended || !time ? "" : time.text, valueTone: time && time.tone,
      word: ended ? (usual ? SERVICE_STATES.expired[0] : word) : "", wordTone: ended && usual ? "danger" : tone,
      action: "open-service", attrs: { id: Number(s.id) || 0 },
    });
  }

  /** «۱۸ گیگ» out of «۱۸ از ۳۰ گیگ», what the panel says is left. */
  function volumeLeftText(s, pct) {
    const match = /^(\S+) از \S+ (.+)$/.exec(faDigits(s.traffic_left_of || ""));
    if (match) return `${match[1]} ${match[2]}`;
    if (s.traffic_left_of) return s.traffic_left_of;
    if (!known(s.traffic)) return "";
    return pct == null ? "نامحدود" : `${num(100 - pct)}٪`;
  }

  /** What is left of the volume and the time, as two rings; a figure the panel did not report has no ring. */
  function serviceRingsHtml(s) {
    const pct = clampPct(s.traffic_pct);
    const volume = volumeLeftText(s, pct);
    const time = timeLeft(s);
    const total = Number(s.plan_days) || 0;
    const timePct = !time || time.days == null ? null : total >= time.days && total > 0 ? (100 * time.days) / total : time.days > 0 ? 100 : 0;
    const rings = (volume ? ringHtml("حجم مانده", volume, pct == null ? null : 100 - pct, volumeTone(pct)) : "")
      + (time ? ringHtml("زمان مانده", time.text === NO_END ? "نامحدود" : time.text, timePct, time.tone) : "");
    return rings && `<span class="rings">${rings}</span>`;
  }

  /** The card of one service: its name and state, what is left, then its two buttons. ``open`` makes the top its own page's button. */
  function serviceCardHtml(s, features, { title, dir, own, open, pending, noticeHtml } = {}) {
    const [word, tone] = serviceState(s);
    const wait = pending && !s.traffic ? '<span class="rings is-waiting" aria-hidden="true"><i></i><i></i></span>' : "";
    const top = `<span class="service-card-name"><strong class="card-title"${dir ? ` dir="${dir}"` : ""}>${esc(title)}</strong>${stateHtml(word, tone)}</span>
      ${own ? `<bdi class="muted sm service-card-own" dir="ltr">${esc(own)}</bdi>` : ""}${wait || serviceRingsHtml(s)}`;
    return `<section class="card service-card" aria-label="سرویس">
      ${open ? `<button type="button" class="service-open" data-action="open-service" data-id="${Number(s.id) || 0}">${top}</button>` : top}
      ${noticeHtml || ""}${serviceButtonsHtml(s, features, { pending })}
    </section>`;
  }

  /** One fact of the service; nothing when the panel did not report it. */
  function momentRow(label, iso) {
    const text = core.formatRelative(iso);
    return text ? rowHtml({ title: label, value: text, fact: true }) : "";
  }

  function serviceFactsHtml(s) {
    // An unlimited service has no figure in its ring, so what was used is said here.
    const used = clampPct(s.traffic_pct) == null && !s.traffic_left_of ? known(s.traffic) : "";
    const starts = isOnHoldStatus(s.status) || s.pending_start;
    const volume = /^\S+ از (\S+ .+)$/.exec(faDigits(s.traffic_left_of || ""));
    return listHtml("مشخصات", [
      s.plan_name && rowHtml({ title: "پلن", value: s.plan_name, fact: true }),
      volume && rowHtml({ title: "حجم", value: volume[1], fact: true }),
      used && rowHtml({ title: "مصرف", value: faDigits(used), fact: true }),
      s.display_name && rowHtml({ title: "نام در پنل", valueHtml: `<bdi dir="ltr">${esc(s.username)}</bdi>`, fact: true }),
      starts ? rowHtml({ title: "شروع", value: "از اولین اتصال", fact: true })
        : s.expire_at && rowHtml({ title: "پایان", value: core.formatDateTime(s.expire_at), fact: true }),
      momentRow("آخرین اتصال", s.online_at),
      momentRow("اولین اتصال", s.first_connected_at),
      momentRow("آخرین آپدیت اشتراک", s.sub_updated_at),
      s.client_app && rowHtml({ title: "برنامه", valueHtml: `<bdi dir="ltr">${esc(s.client_app)}</bdi>`, fact: true }),
      momentRow("اطلاعات از", s.info_fetched_at),
    ]);
  }

  /** Whether the service still takes a renewal or a change: neither cancelled, on its way out, nor held by staff. */
  function isServiceOpen(s) {
    return !s.is_cancelled && !s.cancellation_pending && !s.admin_hold;
  }

  /** The two things a customer comes for: renew, and copy the link; on a paused service going on is the first. ``pending`` keeps the copy button's place. */
  function serviceButtonsHtml(s, features, { pending } = {}) {
    const id = Number(s.id) || 0;
    const canRenew = isServiceOpen(s) && features.walletPay;
    const hasLink = pending || core.safeUrl(s.subscription_url);
    if (!canRenew && !hasLink) return "";
    return `<div class="btn-row">
      ${canRenew ? `<button type="button" class="btn${isFrozen(s) ? " ghost" : ""}" data-action="renew" data-id="${id}">${icon("refresh", 18)}تمدید</button>` : ""}
      ${hasLink ? `<button type="button" class="btn${canRenew ? " ghost" : ""}" data-action="copy-link" data-id="${id}"${pending ? " disabled" : ""}>${icon("copy", 18)}کپی لینک</button>` : ""}
    </div>`;
  }

  function serviceLinkHtml(s, features) {
    const id = Number(s.id) || 0;
    if (!core.safeUrl(s.subscription_url)) return "";
    return listHtml("اتصال", [
      features.qr && rowHtml({ title: "کد QR", tile: "qr", action: "show-qr", attrs: { id } }),
      rowHtml({ title: "آموزش اتصال", tile: "book", action: "guides", attrs: { id } }),
      rowHtml({ title: "باز کردن لینک", tile: "link", action: "open-link", attrs: { id }, goIcon: "external" }),
    ]);
  }

  /** One thing to do with the service, a quiet row beside its facts. */
  function actionRow(action, id, label, { kind } = {}) {
    return rowHtml({ title: label, fact: true, action, attrs: kind ? { id, kind } : { id } });
  }

  /** On/off for the service's low-volume and low-time alerts; the switch is the row's only control. */
  function alertSwitchHtml(s) {
    const id = Number(s.id) || 0;
    const on = !s.alerts_muted;
    return `<div class="list-row is-two switch-row">
      ${factIcon("هشدار")}<span class="row-text" id="alerts-label-${id}"><span class="row-title">هشدار حجم و زمان</span><span class="row-sub">${on ? "پیش از تمام شدن خبرتان می‌کنیم" : "برای این سرویس پیامی نمی‌فرستیم"}</span></span>
      ${switchHtml({ on, action: "service-alerts", attrs: { id }, labelledby: `alerts-label-${id}` })}
    </div>`;
  }

  function serviceNameFormHtml(s) {
    const current = String((s && s.display_name) || "");
    return `<form class="code-form" data-form="service-name" data-id="${Number(s.id) || 0}">
      <p class="muted sm">نامی که فقط خودتان می‌بینید؛ نام سرویس در پنل (<bdi dir="ltr">${esc(s.username || "")}</bdi>) و لینک اشتراک عوض نمی‌شود.</p>
      <label class="form-field"><span>نام سرویس</span>
        <input type="text" name="name" maxlength="32" autocomplete="off" dir="auto" value="${esc(current)}" placeholder="مثلاً گوشی مامان"></label>
      <button type="submit" class="btn block">${icon("save", 18)}ذخیره</button>
      ${current ? '<button type="button" class="btn block is-soft-danger" data-action="service-name-clear">' + icon("close", 18) + 'برداشتن نام</button>' : ""}
    </form>`;
  }

  /** Staff turned the service off: say why; the time left is kept and nothing can be changed meanwhile. */
  function adminHoldNoticeHtml(s) {
    if (!s.admin_hold) return "";
    const reason = String(s.admin_hold.reason || "").trim();
    return alertHtml("این سرویس توسط مدیریت غیرفعال شده است",
      `${reason ? `علت: <bdi dir="auto">${esc(reason)}</bdi><br>` : ""}زمان باقی‌مانده حفظ می‌شود. تا فعال شدن دوباره، هیچ تغییری روی این سرویس ممکن نیست.`);
  }

  /** What stops or waits on this screen: the orange notice; ``subHtml`` is escaped by the caller. */
  function alertHtml(title, subHtml) {
    return `<div class="note" role="status"><div class="note-text"><strong>${esc(title)}</strong><span>${subHtml}</span></div></div>`;
  }

  function serviceActionsHtml(s, features) {
    if (s.admin_hold) return "";
    const id = Number(s.id) || 0;
    const open = isServiceOpen(s);
    const manage = features.manage !== false;
    const rows = [
      open && features.walletPay && s.addons_allowed && actionRow("addons", id, "افزایش حجم", { kind: "volume" }),
      open && features.walletPay && s.addons_allowed && actionRow("addons", id, "افزایش زمان", { kind: "duration" }),
      open && manage && s.auto_renew_allowed && actionRow("automation", id, "تمدید خودکار"),
      open && manage && s.reservation_allowed && actionRow("reservation", id, "رزرو پلن"),
      open && manage && s.link_reset_allowed && actionRow("link-reset", id, "تغییر لینک اشتراک"),
      open && manage && s.emergency_allowed && actionRow("emergency", id, "سرویس اضطراری"),
      ...serviceControlRows(s),
      open && actionRow("service-name", id, s.display_name ? "تغییر نام سرویس" : "نام‌گذاری سرویس"),
      open && alertSwitchHtml(s),
    ];
    const cancel = manage
      ? dangerButtonHtml("cancellation", id, "close", s.is_cancelled || s.cancellation_pending ? "وضعیت درخواست لغو" : "درخواست لغو سرویس") : "";
    return listHtml("مدیریت", rows) + cancel;
  }

  /** The one action of a screen that cannot be taken back: a pale red button at its end. */
  function dangerButtonHtml(action, id, iconName, label) {
    return `<button type="button" class="btn block is-soft-danger" data-action="${esc(action)}" data-id="${Number(id) || 0}">${icon(iconName, 18)}${esc(label)}</button>`;
  }

  /** Transfer and freeze rows, only as the server offers them for this service right now. */
  function serviceControlRows(s) {
    const c = s.controls || {};
    const id = Number(s.id) || 0;
    return [
      c.freeze === "pause" && actionRow("service-freeze", id, "توقف موقت سرویس"),
      c.transfer === "start" && actionRow("service-transfer", id, "انتقال به شخص دیگر"),
      c.transfer === "cancel" && actionRow("service-transfer-cancel", id, "لغو لینک انتقال"),
    ];
  }

  /** A paused service says until when and offers to go on now; a change still being applied says so. */
  function freezeNoticeHtml(s) {
    const state = s.controls && s.controls.freeze_state;
    if (!state) return "";
    if (!isFrozen(s)) return alertHtml("تغییر وضعیت توقف در حال اعمال است", "تا چند دقیقهٔ دیگر روی سرویس اعمال می‌شود.");
    const until = core.formatDate(state.resume_by);
    const resume = s.controls.freeze === "resume"
      ? `<button type="button" class="btn block" data-action="service-resume" data-id="${Number(s.id) || 0}">${icon("play", 18)}ادامهٔ سرویس</button>` : "";
    return alertHtml("سرویس متوقف است",
      `${until ? `روز ${esc(until)} خودکار ادامه پیدا می‌کند؛ ` : ""}روزهای باقی‌مانده حفظ شده‌اند.`) + resume;
  }

  /** Days to pause for, as chips with one primary submit; the server checks the range again. */
  function freezeSheetHtml(s) {
    const id = Number(s.id) || 0;
    const days = ((s.controls && s.controls.freeze_days) || []).map(Number).filter((d) => Number.isInteger(d) && d > 0);
    if (!days.length) return errorHtml("توقف موقت برای این سرویس در دسترس نیست.");
    return `<form class="topup-form" data-form="service-freeze" data-id="${id}">
      <p class="muted sm">در مدت توقف سرویس وصل نمی‌شود و روزهای باقی‌مانده‌اش حفظ می‌شود. هر وقت بخواهید از صفحهٔ سرویس ادامه‌اش می‌دهید؛ در پایان مهلت هم خودکار فعال می‌شود.</p>
      <fieldset class="field-group"><legend>چند روز متوقف شود؟</legend>
        <div class="chip-grid">${days.map((d, i) => `<label class="chip"><input type="radio" name="days" value="${d}"${i === 0 ? " checked" : ""}><span>${esc(num(d))} روز</span></label>`).join("")}</div>
      </fieldset>
      <button type="submit" class="btn block">${icon("pause", 18)}توقف سرویس</button>
    </form>`;
  }

  /** Before the link: what a transfer does. After: the one-time link to copy or share. */
  function transferSheetHtml(s, result) {
    const id = Number(s.id) || 0;
    if (!result) {
      const hours = Number(s.controls && s.controls.transfer_hours) || 0;
      return `<p class="muted sm">یک لینک یک‌بارمصرف ساخته می‌شود${hours ? ` که ${esc(num(hours))} ساعت اعتبار دارد` : ""}. هر کس آن را در همین ربات باز کند و بپذیرد صاحب سرویس می‌شود و سرویس از فهرست شما برداشته می‌شود. تمدید خودکار سرویس خاموش می‌شود.</p>
        <button type="button" class="btn block" data-action="service-transfer-make" data-id="${id}">${icon("link", 18)}ساخت لینک انتقال</button>`;
    }
    const link = safeTelegramLink(result.link);
    if (!link) return errorHtml("لینک انتقال ساخته نشد؛ دوباره تلاش کنید.");
    return `<p class="muted sm">این لینک را فقط برای کسی بفرستید که سرویس را به او می‌دهید. تا پذیرفته نشده، از صفحهٔ سرویس لغوش می‌کنید.</p>
      <div class="link-box" dir="ltr">${icon("link", 16)}<span>${esc(link)}</span></div>
      <button type="button" class="btn block" data-action="transfer-copy" data-id="${id}">${icon("copy", 18)}کپی لینک</button>
      <button type="button" class="btn ghost block" data-action="transfer-share" data-id="${id}">${icon("share", 18)}ارسال در تلگرام</button>`;
  }

  /** Only a t.me link to a bot start goes on screen or into a share. */
  function safeTelegramLink(raw) {
    const text = String(raw || "");
    return /^https:\/\/t\.me\/[A-Za-z0-9_]{3,64}\?start=[A-Za-z0-9_-]{1,64}$/.test(text) ? text : "";
  }

  function serviceImportFormHtml() {
    return `<form class="code-form" data-form="service-import">
      <p class="muted sm">لینک اشتراک سرویسی را که بیرون از ربات گرفته‌اید وارد کنید. فقط سرویس‌های همین فروشگاه که به حساب دیگری وصل نیستند اضافه می‌شوند.</p>
      <label class="form-field"><span>لینک اشتراک</span>
        <input type="url" name="link" maxlength="2048" autocomplete="off" spellcheck="false" dir="ltr" inputmode="url" placeholder="https://…" required></label>
      <button type="submit" class="btn block">${icon("plus", 18)}افزودن سرویس</button>
    </form>`;
  }

  function serviceDetailHtml(s, features) {
    const name = serviceName(s);
    return `${adminHoldNoticeHtml(s)}
      ${freezeNoticeHtml(s)}
      ${serviceCardHtml(s, features, { ...name, noticeHtml: serviceErrorHtml(s) })}
      ${serviceFactsHtml(s)}
      ${serviceLinkHtml(s, features)}
      ${serviceActionsHtml(s, features)}`;
  }

  /** The catalog price with its unit small, as every amount in a row; the offer's old price and deadline stay with it. */
  function priceHtml(quote) {
    const unit = esc(core.currency());
    return root.PGClockCatalogPrice.renderPrice(quote, money, esc).split(`\u00a0${unit}</bdi>`).join(`</bdi>\u00a0<small>${unit}</small>`);
  }

  function planMetaText(p) {
    const days = p.days ? `${num(p.days)} روز` : "نامحدود";
    const gb = p.gb == null || p.gb === "" ? "حجم نامحدود" : `${num(p.gb)} گیگ`;
    return `${days} · ${gb}${deviceMetaText(p.devices)}${p.starts_on_connect === true ? " · شروع از اولین اتصال" : ""}`;
  }

  /** The plan's device limit: null leaves it to the panel (nothing shown), 0 is unlimited. */
  function deviceMetaText(devices) {
    if (typeof devices !== "number" || !Number.isInteger(devices) || devices < 0) return "";
    return devices === 0 ? " · دستگاه نامحدود" : ` · ${num(devices)} دستگاه`;
  }

  /** The length group a plan belongs to on the buy screen; the free trial and the custom plan have their own. */
  function planGroup(plan) {
    return plan.is_trial ? "trial" : `days-${Number(plan.days) || 0}`;
  }

  const TABS_FROM = 6;

  /** Tabs by length once the list is long, as [{ id, label }]; a short list needs none. */
  function planTabs(plans, customOffers) {
    const groups = new Map();
    for (const p of plans || []) {
      groups.set(planGroup(p), p.is_trial ? "تست" : p.days ? `${num(p.days)} روزه` : "بدون زمان");
    }
    if ((customOffers || []).length) groups.set("custom", "دلخواه");
    const count = (plans || []).length + (customOffers || []).length;
    return count >= TABS_FROM && groups.size > 1 ? Array.from(groups, ([id, label]) => ({ id, label })) : [];
  }

  /** What one gigabyte costs in this plan, so two sizes can be compared; "" where there is nothing to divide. */
  function perGigText(p) {
    const price = Number(p.price) || 0;
    const gb = Number(p.gb) || 0;
    return price > 0 && gb > 1 ? `هر گیگ ${num(Math.round(price / gb))}` : "";
  }

  /** One card per choice; the mark and the accent outline say which is chosen. ``customOffers`` come after the plans. */
  function planOptionsHtml(plans, selectedId, customOffers) {
    const offers = customOffers || [];
    if ((!plans || !plans.length) && !offers.length) return emptyHtml("plans", "پلنی برای خرید فعال نیست.");
    return `<div class="plan-cards" role="radiogroup" aria-label="پلن‌ها">${(plans || []).map((p) => {
      const id = Number(p.id) || 0;
      return planCardHtml({
        value: id, checked: id === Number(selectedId), name: p.name, tagHtml: p.is_trial ? badge("تست", "ok") : "",
        meta: planMetaText(p), description: p.description, priceHtml: priceHtml(p), perGig: perGigText(p),
      });
    }).join("")}${offers.map((o) => customPlanOptionHtml(o, selectedId === customKey(o))).join("")}</div>`;
  }

  function planCardHtml({ value, checked, name, tagHtml, meta, description, priceHtml: price, perGig }) {
    return `<label class="plan-card${checked ? " is-selected" : ""}">
        <input type="radio" name="plan" value="${esc(value)}" data-action="select-plan" data-id="${esc(value)}"${checked ? " checked" : ""}>
        <span class="plan-meta"><span class="plan-name"><strong>${esc(name)}</strong>${tagHtml || ""}</span><span class="muted sm">${esc(meta)}</span>${description ? `<span class="muted sm pre-line">${esc(description)}</span>` : ""}</span>
        ${price ? `<span class="plan-price">${price}${perGig ? `<span class="muted">${esc(perGig)}</span>` : ""}</span>` : ""}
      </label>`;
  }

  /* ---------- custom plan (پلن دلخواه) ---------- */

  /** The radio value of a custom offer: the shop's own, or a category's. */
  function customKey(offer) {
    const category = Number(offer && offer.category_id) || 0;
    return category ? "custom-" + category : "custom";
  }

  function isCustomKey(value) {
    return /^custom(-[1-9]\d{0,9})?$/.test(String(value));
  }
  const CUSTOM_FIELDS = { gb: ["حجم", "گیگ"], days: ["مدت", "روز"] };

  function customRangeText(offer) {
    return `${num(offer.min_gb)} تا ${num(offer.max_gb)} گیگ، ${num(offer.min_days)} تا ${num(offer.max_days)} روز`;
  }

  function customPlanOptionHtml(offer, checked) {
    return planCardHtml({
      value: customKey(offer), checked, name: offer.name || "پلن دلخواه", meta: `حجم و مدت با خودتان: ${customRangeText(offer)}`,
    });
  }

  /** Whole number in [min, max], or null; accepts Persian and Arabic digits. */
  function customSizeValue(raw, min, max) {
    const value = core.parseAmount(raw);
    return value !== null && value >= Number(min) && value <= Number(max) ? value : null;
  }

  function customFieldRange(offer, field) {
    return field === "gb" ? [offer.min_gb, offer.max_gb] : [offer.min_days, offer.max_days];
  }

  /** The bot's own wording for a volume or length outside the shop's range. */
  function customRangeError(offer, field) {
    const [min, max] = customFieldRange(offer, field);
    return `${CUSTOM_FIELDS[field][0]} باید بین ${num(min)} تا ${num(max)} باشد`;
  }

  /** The draft moved by ``step`` and kept inside the offer's range. */
  function stepCustomSize(offer, draft, field, step) {
    const [min, max] = customFieldRange(offer, field);
    const current = Number(draft[field]) || Number(min);
    return { ...draft, [field]: Math.min(Number(max), Math.max(Number(min), current + step)) };
  }

  function customStepperHtml(field, value, min, max) {
    const [label, unit] = CUSTOM_FIELDS[field];
    const id = "custom-" + field;
    return `<div class="form-field"><label for="${id}">${label} <span class="muted sm">${esc(num(min))} تا ${esc(num(max))} ${unit}</span></label>
        <span class="stepper">
          <button type="button" class="icon-btn" data-action="custom-step" data-field="${field}" data-step="-1" aria-label="کم کردن ${label}">−</button>
          <input type="text" id="${id}" name="${field}" data-input="custom-size" data-field="${field}" inputmode="numeric" autocomplete="off" dir="ltr" maxlength="7" value="${esc(num(value))}">
          <button type="button" class="icon-btn" data-action="custom-step" data-field="${field}" data-step="1" aria-label="افزودن ${label}">+</button>
        </span></div>`;
  }

  function customQuoteHtml(quote) {
    if (!quote || quote.status === "loading") return `<span class="muted">در حال محاسبه…</span>`;
    if (quote.status === "error") return '<span class="muted">حساب نشد</span>';
    return moneyHtml(quote.data.price);
  }

  /** The volume/length form; ``draft`` is ``{gb, days, quote}`` with ``quote.status`` loading, ready or error. */
  /** Whether the quoted price is known and the wallet covers it: the submit button is enabled only then. */
  function customPayState(quote, wallet) {
    const ready = !!(quote && quote.status === "ready");
    const enough = ready && (Number(quote.data.price) || 0) <= (Number(wallet) || 0);
    return { ready, enough };
  }

  function customLowBalanceHtml(quote, wallet, features) {
    if (quote && quote.status === "error") return noteHtml(quote.error || "محاسبهٔ قیمت ناموفق بود", { danger: true });
    const pay = customPayState(quote, wallet);
    return pay.ready && !pay.enough ? lowBalanceHtml(features) : "";
  }

  function customPlanFormHtml(offer, draft, wallet, features, options) {
    const f = features || {};
    const quote = draft.quote;
    const { enough } = customPayState(quote, wallet);
    const showCode = f.gift !== false && (options || {}).discountCode !== false;
    return `<form class="checkout code-form" data-form="custom-plan" aria-label="پلن دلخواه">
      <div class="form-card">${customStepperHtml("gb", draft.gb, offer.min_gb, offer.max_gb)}
      ${customStepperHtml("days", draft.days, offer.min_days, offer.max_days)}
      ${showCode ? `<label class="form-field"><span>کد تخفیف <span class="muted sm">اختیاری</span></span>
        <input type="text" name="code" maxlength="64" autocomplete="off" dir="ltr" autocapitalize="characters"></label>` : ""}</div>
      ${walletRowHtml(wallet)}
      <div id="custom-low">${customLowBalanceHtml(quote, wallet, f)}</div>
      ${payBarHtml(`<span id="custom-quote">${customQuoteHtml(quote)}</span>`, `<button type="submit" class="btn" id="custom-submit"${enough ? "" : " disabled"}>ادامهٔ خرید${icon("next", 18)}</button>`)}
    </form>`;
  }

  /** The unpaid custom order: what was chosen, any code, then pay, take free (staff) or go back. */
  function customCheckoutHtml(checkout, offer, wallet, options) {
    const enough = Number(checkout.amount) <= (Number(wallet) || 0);
    const discount = Number(checkout.discount) || 0;
    return `<section class="checkout" aria-label="خلاصهٔ سفارش پلن دلخواه">
      ${listHtml("", [
        rowHtml({ title: "پلن", value: (offer && offer.name) || "پلن دلخواه", fact: true }),
        rowHtml({ title: "حجم", value: `${num(checkout.gb)} گیگ`, fact: true }),
        rowHtml({ title: "مدت", value: `${num(checkout.days)} روز`, fact: true }),
        discount && rowHtml({ title: "قیمت", valueHtml: `<s>${moneyHtml(checkout.original_amount)}</s>`, fact: true }),
        discount && discountRowHtml(checkout),
        rowHtml({ title: "موجودی کیف پول", valueHtml: moneyHtml(wallet), fact: true }),
      ], "پرداخت")}
      ${checkoutExtrasHtml(options)}
      ${enough ? "" : lowBalanceHtml()}
      <div class="btn-col">
        ${options && options.staffFree ? '<button type="button" class="btn ghost block" data-action="custom-free">' + icon("gift", 18) + 'دریافت رایگان (مدیر)</button>' : ""}
        <button type="button" class="btn block ghost" data-action="checkout-cancel">${icon("close", 18)}تغییر حجم یا مدت</button>
      </div>
      ${checkoutPayBarHtml(checkout, enough)}
    </section>`;
  }

  function lowBalanceHtml(features) {
    return noteHtml("موجودی کیف پول کافی نیست.", {
      danger: true, buttonHtml: (features || {}).topup === false ? "" : toolHtml("شارژ", "topup", { iconName: "plus" }) });
  }

  function walletRowHtml(wallet) {
    return listHtml("", [rowHtml({ title: "موجودی کیف پول", valueHtml: moneyHtml(wallet), fact: true })], "موجودی");
  }

  /** The amount and the one button of a purchase, floating over the bar so both are always in reach. */
  function payBarHtml(amountHtml, buttonHtml) {
    return `<div class="pay-bar"><span class="pay-sum"><span>قابل پرداخت</span><strong>${amountHtml}</strong></span>${buttonHtml}</div>`;
  }

  const SERVICE_NAME_RE = /^[a-z][a-z0-9_]{2,19}$/;
  const SERVICE_NAME_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789";

  /** Lower-cased name, or "" when it breaks the rules (3–20 of a-z 0-9 _, starting with a letter). */
  function validServiceName(value) {
    const name = String(value || "").trim().replace(/^@/, "").toLowerCase();
    return SERVICE_NAME_RE.test(name) ? name : "";
  }

  /** «🎲 تصادفی»: a letter, then seven letters or digits. ``rand`` returns [0, 1). */
  function randomServiceName(rand) {
    const pick = (chars) => chars[Math.floor(rand() * chars.length) % chars.length];
    let name = pick(SERVICE_NAME_CHARS.slice(0, 26));
    for (let i = 0; i < 7; i += 1) name += pick(SERVICE_NAME_CHARS);
    return name;
  }

  function serviceNameFieldHtml(value) {
    return `<label class="form-field"><span>نام سرویس</span>
        <span class="code-line"><input type="text" name="service_name" data-input="service-name" maxlength="20"
          autocomplete="off" autocapitalize="none" spellcheck="false" dir="ltr" value="${esc(value || "")}"
          aria-describedby="service-name-hint">
        <button type="button" class="btn ghost" data-action="random-service-name">${icon("refresh", 18)}تصادفی</button></span>
        <span class="muted sm" id="service-name-hint">حروف انگلیسی کوچک، عدد و _ ؛ ۳ تا ۲۰ نویسه و با یک حرف شروع شود.</span></label>`;
  }

  /** ``options``: ``nameRequired`` shows the name field, ``staffFree`` the free button for shop staff. */
  function checkoutExtrasHtml(options) {
    return options && options.nameRequired ? serviceNameFieldHtml(options.name) : "";
  }

  function staffFreeButtonHtml(plan, options) {
    return options && options.staffFree
      ? `<button type="button" class="btn ghost block" data-action="buy-free" data-id="${Number(plan.id) || 0}">${icon("gift", 18)}دریافت رایگان (مدیر)</button>`
      : "";
  }

  /**
   * ``features`` (from the app) hides the code row and top-up button where a shop has not opened them;
   * ``options.discountCode === false`` hides the code row where the shop turned codes off.
   */
  function checkoutHtml(plan, wallet, features, options) {
    if (!plan) return `<p class="lead">یک پلن را انتخاب کنید.</p>`;
    const f = features || {};
    const showCode = !plan.is_trial && f.gift !== false && (options || {}).discountCode !== false;
    const price = Number(plan.price) || 0;
    const enough = price <= (Number(wallet) || 0);
    return `<section class="checkout" aria-label="خلاصهٔ سفارش">
      ${listHtml("", [
        rowHtml({ title: "موجودی کیف پول", valueHtml: moneyHtml(wallet), fact: true }),
        showCode && rowHtml({ title: "کد تخفیف دارید؟", fact: true, action: "discount-open" }),
      ], "پرداخت")}
      ${checkoutExtrasHtml(options)}
      ${enough ? "" : lowBalanceHtml(f)}
      ${staffFreeButtonHtml(plan, options)}
      ${payBarHtml(moneyHtml(price), `<button type="button" class="btn" data-action="buy" data-id="${Number(plan.id) || 0}"${enough ? "" : " disabled"}>${plan.is_trial ? "دریافت تست" : "ادامهٔ خرید"}${icon("next", 18)}</button>`)}
    </section>`;
  }

  /** The window of a discount code for the plan chosen under it. */
  function discountFormHtml() {
    return `<form class="code-form" data-form="discount">
      <label class="form-field"><span class="visually-hidden">کد تخفیف</span>
        <input type="text" name="code" maxlength="64" autocomplete="off" dir="ltr" autocapitalize="characters"></label>
      <button type="submit" class="btn block">${icon("check", 18)}اعمال کد</button>
    </form>`;
  }

  function buyConfirmHtml(plan) {
    if (!plan) return emptyHtml("plans", "پلن انتخاب نشده است.");
    const pid = Number(plan.id) || 0;
    const confirmLabel = plan.is_trial ? "تأیید و دریافت سرویس تست" : "تأیید و پرداخت از کیف پول";
    return `${listHtml("", [
        rowHtml({ title: "پلن", valueHtml: `${esc(plan.name)}`, fact: true }),
        rowHtml({ title: "مبلغ", valueHtml: `${priceHtml(plan)}`, fact: true }),
      ], "خلاصه")}
      <p class="sm">${esc(planMetaText(plan))}</p>
      <div class="btn-col">
        <button type="button" class="btn block" data-action="confirm-buy" data-id="${pid}">${icon("check", 18)}${esc(confirmLabel)}</button>
        <button type="button" class="btn block ghost" data-action="close-sheet">${icon("close", 18)}انصراف</button>
      </div>`;
  }

  function discountedCheckoutHtml(checkout, plan, wallet, options) {
    const enough = Number(checkout.amount) <= (Number(wallet) || 0);
    return `<section class="checkout" aria-label="خلاصهٔ سفارش با تخفیف">
      ${listHtml("", [
        rowHtml({ title: "پلن", value: plan ? plan.name : "", fact: true }),
        rowHtml({ title: "قیمت", valueHtml: `<s>${moneyHtml(checkout.original_amount)}</s>`, fact: true }),
        discountRowHtml(checkout),
        rowHtml({ title: "موجودی کیف پول", valueHtml: moneyHtml(wallet), fact: true }),
      ], "پرداخت")}
      ${checkoutExtrasHtml(options)}
      ${enough ? "" : lowBalanceHtml()}
      <button type="button" class="btn block ghost" data-action="checkout-cancel">${icon("close", 18)}برداشتن کد</button>
      ${checkoutPayBarHtml(checkout, enough)}
    </section>`;
  }

  function discountRowHtml(checkout) {
    return rowHtml({
      title: "تخفیف", titleHtml: `تخفیف <bdi dir="ltr">${esc(checkout.code)}</bdi>`, fact: true, valueTone: "ok",
      valueHtml: `<span class="tx-amt"><span aria-hidden="true">−</span>${moneyHtml(checkout.discount)}</span>` });
  }

  function checkoutPayBarHtml(checkout, enough) {
    return payBarHtml(moneyHtml(checkout.amount), `<button type="button" class="btn" data-action="checkout-pay"${enough ? "" : " disabled"}>${icon("check", 18)}پرداخت</button>`);
  }

  function giftFormHtml() {
    return `<form class="code-form" data-form="gift">
      <label class="form-field"><span class="visually-hidden">کد هدیه</span>
        <input type="text" name="code" maxlength="64" autocomplete="off" dir="ltr" autocapitalize="characters"></label>
      <button type="submit" class="btn block">${icon("check", 18)}ثبت کد و شارژ کیف پول</button>
    </form>`;
  }

  // How a plan compares to the service's own plan, as the bot labels it.
  const RENEWAL_RELATIONS = { current: ["پلن فعلی", "ok"], upgrade: ["ارتقا", ""], downgrade: ["تنزل", "warn"] };
  const OTHER_CATEGORY = "none";
  const CATEGORY_CLIP = 300;

  function renewPlanButton(p, serviceId) {
    const relation = RENEWAL_RELATIONS[p.relation];
    return `<button type="button" class="plan-option" data-action="preview-renew" data-id="${Number(serviceId) || 0}" data-plan="${Number(p.id) || 0}">
        <span class="plan-meta"><span class="plan-name"><strong>${esc(p.name)}</strong></span><span class="muted sm">${esc(planMetaText(p))}${relation ? ` · ${badge(relation[0], relation[1])}` : ""}</span>${p.description ? `<span class="muted sm pre-line">${esc(p.description)}</span>` : ""}</span>
        <span class="plan-price">${priceHtml(p)}</span>${icon("chevron", 16)}
      </button>`;
  }

  function renewPlansHtml(plans, serviceId) {
    const list = (plans || []).filter((p) => !p.is_trial);
    if (!list.length) return emptyHtml("refresh", "پلنی برای تمدید فعال نیست.");
    return `<p class="muted sm">پلن تمدید را انتخاب کنید؛ پیش از پرداخت، نتیجه را می‌بینید.</p>
      <div class="plan-list">${list.map((p) => renewPlanButton(p, serviceId)).join("")}</div>`;
  }

  /** The start of a category's description in the list; the category itself shows all of it, like the bot. */
  function clipDescription(text) {
    const chars = Array.from(String(text || "").trim());
    return chars.length <= CATEGORY_CLIP ? chars.join("") : `${chars.slice(0, CATEGORY_CLIP - 1).join("").trimEnd()}…`;
  }

  function renewCategoryButton(serviceId, key, name, count, description) {
    return `<button type="button" class="plan-option" data-action="renew-category" data-id="${Number(serviceId) || 0}" data-cat="${esc(key)}">
        <span class="plan-meta"><strong>${esc(name)}</strong><span class="muted sm">${esc(num(count))} پلن</span>${description ? `<span class="muted sm pre-line">${esc(clipDescription(description))}</span>` : ""}</span>${icon("chevron", 16)}
      </button>`;
  }

  /** The plan that fits the customer's real usage, above the list; nothing when the server has no suggestion. */
  function renewSuggestionHtml(suggestion, serviceId) {
    if (!suggestion || !suggestion.plan) return "";
    return `<p class="sm">${esc(suggestion.reason)}</p><div class="plan-list">${renewPlanButton(suggestion.plan, serviceId)}</div>`;
  }

  /** The service's own plan first, then the shop's categories (and «سایر»), like the bot. */
  function renewChoicesHtml(data, serviceId) {
    const d = data || {};
    if (d.unavailable) return emptyHtml("refresh", d.unavailable);
    const suggested = renewSuggestionHtml(d.suggestion, serviceId);
    if (!d.grouped) return suggested + renewPlansHtml(d.plans, serviceId) + planChangeEntryHtml(d, serviceId);
    const categories = (d.categories || []).filter((c) => (c.plans || []).length);
    const other = d.other || [];
    if (!d.current && !categories.length && !other.length) return emptyHtml("refresh", "پلنی برای تمدید فعال نیست.");
    const buttons = categories.map((c) => renewCategoryButton(serviceId, String(Number(c.id) || 0), c.name, c.plans.length, c.description));
    if (other.length) buttons.push(renewCategoryButton(serviceId, OTHER_CATEGORY, "سایر", other.length));
    return `${suggested}<p class="muted sm">پلن فعلی را تمدید کنید یا از دسته‌ها پلن دیگری انتخاب کنید؛ پیش از پرداخت، نتیجه را می‌بینید.</p>
      ${d.current ? `<div class="plan-list">${renewPlanButton(d.current, serviceId)}</div>` : ""}
      <div class="plan-list">${buttons.join("")}</div>${planChangeEntryHtml(d, serviceId)}`;
  }

  /** The way to a dearer plan before the period ends; only when the server says this service may. */
  function planChangeEntryHtml(d, serviceId) {
    return d.plan_change
      ? `<button type="button" class="btn ghost block" data-action="plan-change" data-id="${Number(serviceId) || 0}">${icon("swap", 18)}تغییر پلن</button>`
      : "";
  }

  /** Plans to move to, as one list for a service and for a representative: the plan comes first, its ways next. */
  function planPickHtml(plans, meta, action, serviceId) {
    const sid = Number(serviceId) || 0;
    return `<p class="muted sm">قیمت‌ها برای تغییر از همین حالا هستند.</p>
      <div class="plan-list">${plans.map((p) => `<button type="button" class="plan-option" data-action="${action}" data-id="${sid}" data-plan="${Number(p.id) || 0}">
        <span class="plan-meta"><span class="plan-name"><strong>${esc(p.name)}</strong>${p.label ? ` ${badge(p.label, "info")}` : ""}</span><span class="muted sm">${esc(meta(p))}</span>${p.description ? `<span class="muted sm pre-line">${esc(p.description)}</span>` : ""}</span>
        <span class="plan-price">${priceHtml({ price: p.from_amount })}</span>${icon("chevron", 16)}
      </button>`).join("")}</div>`;
  }

  function payWayHtml(way) {
    return way.way === "next_period" ? `انتخاب با ${moneyHtml(way.amount)}` : `پرداخت ${moneyHtml(way.amount)} از کیف پول`;
  }

  /** The ways to one plan, each with its result, its price and its own button. */
  function planWaysHtml(plan, ways, { confirm, back, serviceId, payHtml = payWayHtml }) {
    const sid = Number(serviceId) || 0;
    const pid = Number(plan.id) || 0;
    const body = (ways || []).map((way, index) => groupHtml(way.title, `<p class="sm">${esc(faDigits(way.text))}</p>
        ${previewWarningsHtml(way.warnings)}
        ${previewLinesHtml(way.lines)}
        <button type="button" class="btn block${index ? " ghost" : ""}" data-action="${confirm}" data-id="${sid}" data-plan="${pid}" data-way="${esc(way.way)}">${icon("check", 18)}<span>${payHtml(way)}</span></button>`));
    return `<p><strong>${esc(plan.name)}</strong>${plan.note ? `<br><span class="muted sm">${esc(plan.note)}</span>` : ""}</p>
      ${body.join("")}
      <button type="button" class="btn ghost block" data-action="${back}" data-id="${sid}">${icon("back", 18)}پلن‌های دیگر</button>`;
  }

  function planChangeListHtml(data, serviceId) {
    const plans = (data && data.plans) || [];
    if (!plans.length) return emptyHtml("plans", (data && data.nothing) || "پلن دیگری برای تغییر وسط دوره نیست.");
    return planPickHtml(plans, planMetaText, "plan-change-pick", serviceId);
  }

  function planChangeWaysHtml(plan, serviceId) {
    const ways = (plan.offers || []).map((offer) => ({ ...offer, text: offer.explanation }));
    return planWaysHtml(plan, ways, { confirm: "confirm-plan-change", back: "plan-change", serviceId });
  }

  function resellerPlanMeta(p) {
    return [p.gb ? `${num(p.gb)} گیگ` : "حجم نامحدود", p.users ? `${num(p.users)} کاربر` : "کاربر نامحدود",
      p.days ? `${num(p.days)} روز` : "بدون انقضا"].join(" · ");
  }

  function resellerPlansHtml(plans) {
    if (!(plans || []).length) return emptyHtml("plans", "پلن دیگری برای تغییر نیست.");
    return planPickHtml(plans, resellerPlanMeta, "res-plan-pick");
  }

  function resellerPlanWaysHtml(plan) {
    return planWaysHtml({ ...plan, note: resellerPlanMeta(plan) }, plan.ways, { confirm: "res-plan-confirm", back: "res-plans" });
  }

  /** One category's plans; «سایر» is the plans without a category. Null when the key is unknown. */
  function renewCategoryHtml(data, serviceId, key) {
    const d = data || {};
    const category = key === OTHER_CATEGORY
      ? { name: "سایر", plans: d.other || [] }
      : (d.categories || []).find((c) => String(Number(c.id) || 0) === String(key));
    if (!category || !(category.plans || []).length) return null;
    return `<p><strong>${esc(category.name)}</strong></p>
      ${category.description ? `<p class="muted sm pre-line">${esc(category.description)}</p>` : ""}
      <div class="plan-list">${category.plans.map((p) => renewPlanButton(p, serviceId)).join("")}</div>
      <button type="button" class="btn ghost block" data-action="renew-groups" data-id="${Number(serviceId) || 0}">${icon("back", 18)}بازگشت به دسته‌ها</button>`;
  }

  /** The server's result lines: «حجم پلن: 30 گیگ» is a named value, any other line is a note under the card. */
  function previewLinesHtml(lines) {
    const facts = [];
    const notes = [];
    for (const line of lines || []) {
      const [, name, value] = /^([^:]{2,40}): (.+)$/.exec(faDigits(line)) || [];
      if (name) facts.push(rowHtml({ title: name, value, fact: true }));
      else notes.push(`<p class="sm">${esc(faDigits(line))}</p>`);
    }
    return listHtml("", facts, "نتیجه") + notes.join("");
  }

  /** A warning in red; the bot's leading sign is dropped, the colour says it. */
  function previewWarningsHtml(lines) {
    return (lines || []).map((line) =>
      `<p class="inline-error" role="alert">${esc(faDigits(line).replace(/^[^\p{L}\p{N}]+/u, ""))}</p>`).join("");
  }

  function renewPreviewHtml(preview, serviceId, planId) {
    const sid = Number(serviceId) || 0;
    const pid = Number(planId) || 0;
    return `${listHtml("", [
        rowHtml({ title: "پلن", valueHtml: `${esc(preview.plan_name)}`, fact: true }),
        rowHtml({ title: "مبلغ", valueHtml: `${priceHtml(preview)}`, fact: true }),
      ], "خلاصه")}
      ${previewWarningsHtml(preview.warnings)}
      ${previewLinesHtml(preview.lines)}
      ${preview.notice ? `<p class="muted sm">${esc(faDigits(preview.notice))}</p>` : ""}
      <div class="btn-col">
        <button type="button" class="btn block" data-action="confirm-renew" data-id="${sid}" data-plan="${pid}">${icon("check", 18)}تأیید و پرداخت از کیف پول</button>
        <button type="button" class="btn ghost block" data-action="renew" data-id="${sid}">${icon("refresh", 18)}انتخاب پلن دیگر</button>
      </div>`;
  }

  function addonPacksHtml(packs, serviceId) {
    if (!packs || !packs.length) return emptyHtml("plus", "فروشگاه الان بستهٔ حجم یا زمان برای این سرویس نگذاشته است.");
    const sid = Number(serviceId) || 0;
    return `<p class="muted sm">بسته را انتخاب کنید؛ پیش از پرداخت، نتیجه را می‌بینید.</p>
      <div class="plan-list">${packs.map((p) => `<button type="button" class="plan-option" data-action="preview-addon" data-id="${sid}" data-pack="${Number(p.id) || 0}">
        <span class="plan-meta"><strong>${esc(p.name)}</strong><span class="muted sm"><bdi>+${esc(faDigits(p.amount_label))}</bdi></span>${p.description ? `<span class="muted sm">${esc(p.description)}</span>` : ""}</span>
        <span class="plan-price">${priceHtml(p)}</span>${icon("chevron", 16)}
      </button>`).join("")}</div>`;
  }

  function addonPreviewHtml(preview, serviceId, packId, kind) {
    const sid = Number(serviceId) || 0;
    const pid = Number(packId) || 0;
    const k = kind === "duration" ? "duration" : "volume";
    return `${listHtml("", [
        rowHtml({ title: "بسته", valueHtml: `${esc(preview.pack_name)}`, fact: true }),
        rowHtml({ title: "افزایش", valueHtml: `<bdi>+${esc(faDigits(preview.amount_label))}</bdi>`, fact: true }),
        rowHtml({ title: "مبلغ", valueHtml: `${priceHtml(preview)}`, fact: true }),
      ], "خلاصه")}
      ${previewWarningsHtml(preview.warnings)}
      ${previewLinesHtml(preview.lines)}
      ${preview.notice ? `<p class="muted sm">${esc(faDigits(preview.notice))}</p>` : ""}
      <div class="btn-col">
        <button type="button" class="btn block" data-action="confirm-addon" data-id="${sid}" data-pack="${pid}">${icon("check", 18)}تأیید و پرداخت از کیف پول</button>
        <button type="button" class="btn ghost block" data-action="addons" data-id="${sid}" data-kind="${esc(k)}">${icon("swap", 18)}انتخاب بسته دیگر</button>
      </div>`;
  }

  const OTHER_CATEGORY_NOTE = "با پلن دستهٔ دیگر، سرویس از نو شروع می‌شود و حجم و زمان مانده منتقل نمی‌شود.";

  function automationHtml(data, serviceId) {
    const sid = Number(serviceId) || 0;
    const actions = (data && data.actions) || [];
    return `<p class="muted sm">با روشن کردن هر گزینه، خرید تکرارشونده با قیمت فعلی از کیف پول انجام می‌شود. بستهٔ زمان یا حجم برای مورد تمام‌شده اولویت دارد؛ در غیر این صورت تمدید کامل انجام می‌شود.</p>
      ${data && data.needs_review ? `<p class="inline-error">سفارش #${num(data.pending_order_id)} نیاز به بررسی پشتیبانی دارد؛ اجرای خودکار متوقف است.</p>` : ""}
      ${actions.map((a) => `<form class="auto-form" data-form="automation" data-id="${sid}" data-auto-action="${esc(a.action)}">
        <div class="card list-card" role="group" aria-label="${esc(`انتخاب پلن یا بسته برای ${a.label}`)}">
          <label class="list-row check-row"><input type="checkbox" name="enabled"${a.enabled ? " checked" : ""}><span>${esc(a.label)}</span></label>
          ${pickRowsHtml((a.choices || []).map((c) => ({ value: Number(c.id) || 0, label: `${c.name}${c.other_category ? "، دستهٔ دیگر" : ""}`, valueHtml: moneyHtml(c.price) })), a.choice_id, { name: "choice_id" })}
        </div>
        ${(a.choices || []).some((c) => c.other_category) ? `<p class="muted sm">${esc(OTHER_CATEGORY_NOTE)}</p>` : ""}
        ${a.unavailable ? '<p class="inline-error">گزینهٔ قبلی حذف یا غیرفعال شده؛ پلن یا بستهٔ جدید انتخاب کنید.</p>' : ""}
        <button type="submit" class="btn block">${icon("save", 18)}ذخیره</button>
      </form>`).join("")}`;
  }

  function cancellationQuoteHtml(offer) {
    if (offer.refund === "none") return '<p class="sm">این فروشگاه برای لغو سرویس مبلغی برنمی‌گرداند.</p>';
    const q = offer.quote;
    if (!q) return '<p class="muted sm">پنل الان پاسخ نداد؛ مبلغ برگشتی را ادمین تعیین می‌کند.</p>';
    const lines = [`<p class="sm">مبلغ برگشتی تقریبی: <strong>${esc(money(q.amount))}</strong></p>`];
    if (offer.refund === "remaining") {
      lines.push(`<p class="muted sm">بر اساس ${esc(num(q.remaining_percent))}٪ باقی‌مانده از ${esc(money(q.paid_amount))} پرداختی دورهٔ فعلی</p>`);
    }
    if (Number(offer.fee_percent) > 0) lines.push(`<p class="muted sm">کارمزد لغو (${esc(num(offer.fee_percent))}٪) کم شده است.</p>`);
    if (!offer.auto) lines.push('<p class="muted sm">مبلغ نهایی را ادمین تعیین می‌کند.</p>');
    return lines.join("");
  }

  const CANCEL_AUTO_NOTE = "با ثبت، سرویس همان لحظه غیرفعال و مبلغ به کیف پول برمی‌گردد. این کار برگشت‌پذیر نیست.";
  const CANCEL_MANUAL_NOTE = "پس از ثبت، ادمین درخواست را بررسی می‌کند و تا آن موقع سرویس فعال می‌ماند.";

  // ``offer`` comes from the server's cancellation settings; without it the old rule applies.
  function cancellationHtml(row, serviceId, offer) {
    const sid = Number(serviceId) || 0;
    const canRequest = offer ? Boolean(offer.can_request) : !row || ["rejected", "withdrawn"].includes(row.status);
    const auto = Boolean(offer && offer.auto);
    const statusHtml = row ? `<div class="card inset"><strong>${esc(row.label)}</strong>
        ${row.refund_amount == null ? "" : `<p class="sm">اعتبار برگشتی: ${esc(money(row.refund_amount))}</p>`}
        ${row.operator_note ? `<p class="sm pre-line">${esc(row.operator_note)}</p>` : ""}</div>` : "";
    const blocked = offer && !canRequest && !row ? `<p class="muted sm">${esc(offer.blocked_reason || "")}</p>` : "";
    const form = canRequest ? `${offer ? `<div class="card inset">${cancellationQuoteHtml(offer)}</div>` : ""}
      <p class="muted sm">${auto ? CANCEL_AUTO_NOTE : CANCEL_MANUAL_NOTE}</p>
      <form data-form="cancellation" data-id="${sid}" data-auto="${auto ? "1" : "0"}">
        <label class="form-field"><span>دلیل لغو</span><textarea name="reason" rows="3" maxlength="1000" required></textarea></label>
        <button type="submit" class="btn block is-danger">${icon("close", 18)}${auto ? "لغو سرویس" : "ثبت درخواست لغو"}</button>
      </form>` : "";
    return `${statusHtml}${blocked}${form}`;
  }

  const RESERVATION_NOTE = "پلنی را انتخاب کنید که بعد از تمام شدن حجم یا زمان این سرویس، یک بار خودکار فعال شود. مبلغ همین حالا از کیف پول پرداخت می‌شود و تا پیش از فعال شدن، با لغو رزرو برمی‌گردد.";

  // ``data`` is the server's sheet: the open reservation, why none can be made, or the plans to choose from.
  function reservationHtml(data, serviceId) {
    const sid = Number(serviceId) || 0;
    const d = data || {};
    if (!d.offered) return emptyHtml("timer", d.message || "رزرو پلن برای این سرویس فعال نیست.");
    const r = d.reservation;
    if (r) {
      const warning = r.other_category ? `<p class="muted sm">${esc(d.other_category_warning || "")}</p>` : "";
      const cancel = r.can_cancel ? `<form data-form="reservation-cancel" data-id="${sid}">
          <button type="submit" class="btn block is-danger">${icon("close", 18)}لغو رزرو و برگشت مبلغ</button>
        </form>` : "";
      return `<div class="card inset"><strong>${esc(r.plan_name)}</strong>
          <p class="sm">مبلغ پرداخت‌شده: ${esc(money(r.amount))}</p>
          ${Number(r.discount) > 0 ? `<p class="muted sm">تخفیف ${esc(money(r.discount))} با کد <bdi dir="ltr">${esc(r.discount_code)}</bdi></p>` : ""}
          <p class="muted sm">${esc(r.status_label)}</p>${warning}</div>${cancel}`;
    }
    if (d.blocked_reason) {
      return `<p class="inline-error">${esc(d.blocked_reason)}</p>
        <button type="button" class="btn ghost block" data-action="automation" data-id="${sid}">${icon("auto", 18)}تمدید خودکار</button>`;
    }
    const plans = Array.isArray(d.plans) ? d.plans : [];
    if (!plans.length) return emptyHtml("timer", d.empty_reason || "پلنی برای رزرو این سرویس نیست.");
    return `<p class="muted sm">${esc(RESERVATION_NOTE)}</p>
      ${listHtml("", plans.map((p) => rowHtml({
        title: p.name, sub: p.other_category ? "دستهٔ دیگر" : "", valueHtml: moneyHtml(p.price), action: "reservation-pick", attrs: { id: sid, plan: Number(p.id) || 0 },
      })), "پلن‌های قابل رزرو")}`;
  }

  // The confirm step for one plan of the sheet; the form carries the price shown so a change is refused.
  // ``quote`` is the server's answer for a discount code: its price, the reduction and the code.
  function reservationConfirmHtml(data, serviceId, planId, quote) {
    const sid = Number(serviceId) || 0;
    const d = data || {};
    const plan = (Array.isArray(d.plans) ? d.plans : []).find((p) => Number(p.id) === Number(planId));
    if (!plan) return errorHtml("این پلن برای رزرو در دسترس نیست.");
    const pid = Number(plan.id) || 0;
    const price = Math.max(Number((quote || plan).price) || 0, 0);
    const code = quote ? String(quote.code || "") : "";
    const codeForm = d.discount_code_enabled && !quote ? `<form class="code-form" data-form="reservation-code" data-id="${sid}" data-plan="${pid}">
        <label class="form-field"><span>کد تخفیف <span class="muted sm">اختیاری</span></span>
          <span class="code-line"><input type="text" name="code" maxlength="64" autocomplete="off" dir="ltr" autocapitalize="characters">
          <button type="submit" class="btn ghost">${icon("tag", 18)}اعمال</button></span></label>
      </form>` : "";
    const warning = plan.other_category ? `<p class="sm" role="alert">${esc(d.other_category_warning || "")}</p>` : "";
    return `<div class="card inset"><strong>${esc(plan.name)}</strong>
        <p class="sm">مبلغ: ${esc(money(price))} (همین حالا از کیف پول)</p>
        ${quote ? `<p class="muted sm">${esc(money(quote.discount))} تخفیف با کد <bdi dir="ltr">${esc(code)}</bdi></p>` : ""}
        <p class="muted sm">موجودی کیف پول: ${esc(money(Math.max(Number(d.wallet) || 0, 0)))}</p></div>
      ${warning}${codeForm}
      <p class="muted sm">با تمام شدن حجم یا زمان سرویس، این پلن یک بار خودکار فعال می‌شود.</p>
      <form data-form="reservation" data-id="${sid}" data-plan="${pid}" data-price="${price}" data-code="${esc(code)}">
        <button type="submit" class="btn block">${icon("check", 18)}پرداخت و رزرو</button>
      </form>
      <button type="button" class="btn ghost block" data-action="reservation" data-id="${sid}">${icon("swap", 18)}انتخاب پلن دیگر</button>`;
  }

  const LINK_RESET_NOTE = "لینک فعلی همین لحظه از کار می‌افتد و همهٔ دستگاه‌هایی که با آن وصل‌اند قطع می‌شوند. لینک جدید را باید روی هر دستگاه دوباره وارد کنید.";

  // ``data`` is the server's offer: whether the change is open to this service and how many are left.
  function linkResetHtml(data, serviceId) {
    const sid = Number(serviceId) || 0;
    const offer = data || {};
    if (!offer.offered) return emptyHtml("link", "تغییر لینک برای این سرویس فعال نیست.");
    const left = Math.max(Number(offer.left) || 0, 0);
    const note = `<p class="sm" role="alert">${esc(LINK_RESET_NOTE)}</p>`;
    if (!left) return `${note}<p class="muted sm">سقف تغییر لینک این سرویس در ۳۰ روز گذشته پر شده است.</p>`;
    return `${note}
      <p class="muted sm">در ۳۰ روز گذشته ${esc(faDigits(left))} بار دیگر می‌توانید لینک این سرویس را عوض کنید.</p>
      <form data-form="link-reset" data-id="${sid}">
        <button type="submit" class="btn block is-danger">${icon("link", 18)}تغییر لینک اشتراک</button>
      </form>`;
  }

  // ``data`` is the server's offer: the gift and the cooldown, or that the service is not offered it.
  function emergencyHtml(data, serviceId) {
    const sid = Number(serviceId) || 0;
    const offer = data || {};
    if (!offer.offered) return emptyHtml("alert", "سرویس اضطراری برای این سرویس فعال نیست.");
    const price = Number(offer.price) || 0;
    const cost = price > 0 ? `هزینه: ${esc(money(price))}، هنگام تأیید از کیف پول.` : "رایگان.";
    return `<p class="sm">اگر حجم یا زمان این سرویس تمام شده، ${esc(faDigits(Number(offer.gb) || 0))} گیگ و ${esc(faDigits(Number(offer.hours) || 0))} ساعت می‌گیرید تا بتوانید تمدید کنید. ${cost}</p>
      <p class="muted sm">هر سرویس هر ${esc(faDigits(Number(offer.cooldown_days) || 0))} روز فقط یک بار سرویس اضطراری می‌گیرد.</p>
      <form data-form="emergency" data-id="${sid}">
        <button type="submit" class="btn block">${icon("timer", 18)}درخواست سرویس اضطراری</button>
      </form>`;
  }

  function emergencyResultHtml(result) {
    if (result && result.status === "applied") return '<p class="sm">سرویس اضطراری فعال شد.</p>';
    return '<p class="sm">درخواست ثبت شد؛ بعد از تأیید پشتیبانی در ربات خبر می‌دهیم.</p>';
  }

  // After the change: the new link when the panel answered, otherwise a note to check back.
  function linkResetResultHtml(result, serviceId) {
    const sid = Number(serviceId) || 0;
    const url = result && result.status === "done" ? core.safeUrl(result.subscription_url) : "";
    if (url) {
      return `<p class="sm">لینک اشتراک عوض شد و لینک قبلی دیگر کار نمی‌کند.</p>
        <div class="link-box" dir="ltr">${icon("link", 16)}<span>${esc(url)}</span></div>
        <div class="btn-row"><button type="button" class="btn" data-action="copy-link" data-id="${sid}">${icon("copy", 18)}کپی لینک جدید</button></div>`;
    }
    return `<p class="sm">درخواست به سرور رسید ولی پاسخش هنوز نیامده. تا چند دقیقهٔ دیگر لینک جدید در جزئیات سرویس دیده می‌شود؛ لطفاً دوباره تلاش نکنید.</p>`;
  }

  function qrHtml(pngBase64) {
    const data = String(pngBase64 || "");
    if (!/^[A-Za-z0-9+/]+=*$/.test(data)) return errorHtml("ساخت QR ناموفق بود.");
    return `<div class="qr-frame"><img alt="QR کد لینک اشتراک" src="data:image/png;base64,${data}"></div>
      <p class="muted sm center">برای افزودن اشتراک، این کد را در برنامهٔ اتصال اسکن کنید.</p>`;
  }

  /** «−۱۵۰٬۰۰۰ تومان» in the text colour, «+۱۷۵٬۰۰۰ تومان» in green; the sign is also said in words. */
  function signedHtml(amount, unit, [plus, minus]) {
    const n = Number(amount) || 0;
    const sign = n > 0 ? "+" : n < 0 ? "−" : "";
    return `<span class="visually-hidden">${n < 0 ? minus : plus}</span><bdi dir="ltr"><span aria-hidden="true">${sign}</span>${esc(num(Math.abs(n)))}</bdi>${unit ? `\u00a0<small>${esc(unit)}</small>` : ""}`;
  }

  function activityHtml(rows) {
    if (!rows || !rows.length) return "";
    return rows.map((a) => rowHtml({
      title: faDigits(a.reason || "تراکنش"), sub: core.formatDateTime(a.created_at),
      valueHtml: signedHtml(a.amount, core.currency(), ["واریز", "برداشت"]), valueTone: Number(a.amount) > 0 ? "ok" : "",
    })).join("");
  }

  // Order states that need a word in the list; a delivered order is the usual one and says nothing.
  const ORDER_TONES = { rejected: "danger", cancelled: "", pending: "warn", awaiting_receipt: "warn" };

  /** The customer's orders, newest first; ``hasMore`` adds the button for the next older page. */
  function ordersHtml(items, hasMore) {
    if (!items || !items.length) return emptyHtml("receipt", "هنوز سفارشی ثبت نکرده‌اید.");
    const rows = items.map((o) => {
      const title = [o.kind, o.plan_name].filter(Boolean).join(" ");
      const state = o.status === "delivered" ? "" : badge(o.status_text, ORDER_TONES[o.status] || "");
      const hint = o.delayed ? `<br>${badge("بیش از معمول طول کشیده؛ اگر تا چند دقیقهٔ دیگر تحویل نشد، تیکت بزنید.", "warn")}` : "";
      const when = `<bdi>#${esc(num(o.id))}</bdi> · ${esc(core.formatDateTime(o.created_at))}`;
      return rowHtml({ title: title || "سفارش", subHtml: `${state ? state + " · " : ""}${when}${hint}`, valueHtml: moneyHtml(o.amount) });
    });
    return `${listHtml("", rows, "سفارش‌های من")}
      ${hasMore ? '<button type="button" class="btn ghost block" data-action="orders-more">' + icon("more", 18) + 'سفارش‌های قدیمی‌تر</button>' : ""}`;
  }

  /** The one figure a screen is about, with its name over it and one quiet line under it. */
  function headlineHtml({ label, value, unit, sub, subHtml, footer, aria }) {
    const line = subHtml || (sub ? esc(sub) : "");
    return `<section class="card headline" aria-label="${esc(aria || label)}">
      <span class="muted sm">${esc(label)}</span>
      <p class="hero">${figureHtml(value, unit)}</p>
      ${line ? `<p class="muted sm">${line}</p>` : ""}${footer || ""}
    </section>`;
  }

  const TOPUP_STATUS_TONES = { rejected: "danger" };

  function topupFormHtml(options) {
    const methods = (options && options.methods) || [];
    if (!methods.length) {
      return emptyHtml("wallet", options && options.bot_only
        ? "شارژ کیف پول فعلاً فقط از داخل ربات ممکن است."
        : "روش شارژی فعال نیست.");
    }
    const presets = options.presets || [];
    return `<form class="topup-form" data-form="topup">
      <fieldset class="field-group"><legend>مبلغ شارژ</legend>
        <div class="chip-grid">${presets.map((n, i) => `<label class="chip"><input type="radio" name="preset" value="${Number(n) || 0}"${i === 0 ? " checked" : ""}><span><bdi>${esc(money(n))}</bdi></span></label>`).join("")}
          <label class="chip"><input type="radio" name="preset" value="custom"${presets.length ? "" : " checked"}><span>مبلغ دلخواه</span></label>
        </div>
        <label class="form-field"><span class="muted sm">مبلغ دلخواه (<bdi>${esc(money(options.min_amount))}</bdi> تا <bdi>${esc(money(options.max_amount))}</bdi>)</span>
          <input type="text" name="custom_amount" data-input="topup-custom" inputmode="numeric" autocomplete="off" dir="ltr" maxlength="16"></label>
      </fieldset>
      <fieldset class="field-group"><legend>روش پرداخت</legend>
        ${methods.map((m, i) => `<div class="method-option"><label class="method-pick">
          <input type="radio" name="method" value="${esc(m.key)}"${i === 0 ? " checked" : ""}>
          <span class="plan-meta"><strong>${esc(m.label)}</strong>${m.needs_receipt ? `<span class="muted sm">پس از واریز، ${RECEIPT_WANTS[m.receipt_mode] || RECEIPT_WANTS.photo} را بفرستید</span>` : '<span class="muted sm">پرداخت آنلاین و تأیید خودکار</span>'}</span></label>
          ${(m.choices || []).length ? pickList(`dest_${m.key}`, `مقصد ${m.label}`, m.choices.map((c, k) => ({ value: c.id, label: c.label, on: k === 0 }))) : ""}
        </div>`).join("")}
      </fieldset>
      ${options.bot_only ? '<p class="muted sm">روش «بزن به کارت» فقط از داخل ربات در دسترس است.</p>' : ""}
      <button type="submit" class="btn block">${icon("next", 18)}ادامه</button>
    </form>`;
  }

  /** A code, a card number or a link: a touch on the row copies it. */
  function copyRow(label, value) {
    return `<button type="button" class="list-row is-two copy-row" data-action="copy-value" data-value="${esc(value)}" aria-label="کپی ${esc(label)}">
      <span class="row-text"><span class="row-sub">${esc(label)}</span><bdi class="row-title" dir="ltr">${esc(value)}</bdi></span><span class="btn ghost sm copy-cap">${icon("copy", 16)}<span>کپی</span></span></button>`;
  }

  /** The same for one line of a details list: its name, its value and the «کپی» capsule. */
  function copyFactHtml(label, value) {
    return `<button type="button" class="list-row is-fact copy-row" data-action="copy-value" data-value="${esc(value)}" aria-label="کپی ${esc(label)}">
      ${factIcon(label)}<span class="row-text"><span class="row-title">${esc(label)}</span></span><span class="row-value"><bdi dir="ltr">${esc(value)}</bdi></span><span class="btn ghost sm copy-cap">${icon("copy", 16)}<span>کپی</span></span></button>`;
  }

  // A longer code takes the smaller size of the ticket.
  const LONG_CODE = 8;

  function copyPillHtml() {
    return `<span class="shape-copy copy-cap">${icon("copy", 16)}<span>کپی</span></span>`;
  }

  /** The card to pay to, drawn as a card: a touch anywhere on it copies the number (shapes.css). */
  function bankCardHtml(number, holder) {
    const value = String(number || "").trim();
    if (!value) return "";
    // An account number with letters in it stays as the shop wrote it.
    const isCard = !/[^\d۰-۹٠-٩\s-]/.test(value);
    const { bankOf, inFours } = root.PGBanks;
    return `<button type="button" class="bank-card" data-action="copy-value" data-value="${esc(value)}" aria-label="کپی شمارهٔ کارت ${esc(value)}${holder ? `، به نام ${esc(holder)}` : ""}">
      <span><bdi>${esc(isCard ? bankOf(value) : "شمارهٔ حساب")}</bdi>${copyPillHtml()}</span>
      <span class="bank-card-number">${esc(isCard ? inFours(value) : value)}</span>
      <span><bdi>${esc(holder || "")}</bdi></span></button>`;
  }

  /** A discount code as a ticket: the code on one side, what it gives on the other; a touch copies the code. */
  function codeTicketHtml(code, percent) {
    const gives = Number(percent) > 0 ? `<b>${esc(num(percent))}٪</b><small>تخفیف</small>` : icon("tag", 28);
    return `<button type="button" class="ticket" data-action="copy-value" data-value="${esc(code)}" aria-label="کپی کد تخفیف ${esc(code)}">
      <span class="ticket-main"><small>کد تخفیف</small><b${String(code).length > LONG_CODE ? ' class="is-long"' : ""}>${esc(code)}</b>${copyPillHtml()}</span>
      <span class="ticket-side">${gives}</span></button>`;
  }

  const RECEIPT_WANTS = { photo: "تصویر رسید", any: "تصویر رسید یا متن آن", both: "تصویر رسید و متن آن" };

  /** ``mode``: photo, any (a photo, a text or both) or both (the photo and the text). */
  function receiptFormHtml(paymentId, mode) {
    const id = Number(paymentId) || 0;
    const wants = RECEIPT_WANTS[mode] ? mode : "photo";
    const textField = wants === "photo" ? "" : `<label class="form-field"><span>${wants === "both" ? "متن رسید یا پیامک بانک" : "یا متن رسید / پیامک بانک"}</span>
        <textarea name="receipt_text" rows="4" maxlength="1500" placeholder="مبلغ: ۲۵۰٬۰۰۰ تومان&#10;شماره پیگیری: ۱۲۳۴۵۶"></textarea></label>`;
    return `<form class="receipt-form" data-form="receipt" data-id="${id}" data-mode="${wants}">
      <label class="file-field"><span class="file-field-label">انتخاب تصویر رسید</span>
        <span class="muted sm">عکس JPG یا PNG، حداکثر ۸ مگابایت</span>
        <input type="file" name="receipt" class="visually-hidden" accept="image/jpeg,image/png,image/*" data-input="receipt-file"></label>
      ${textField}
      <p class="muted sm">رسید برای شما در ربات هم فرستاده می‌شود؛ از خود ربات هم می‌توانید بفرستید.</p>
      <button type="submit" class="btn block">${icon("send", 18)}ارسال رسید</button>
    </form>`;
  }

  /** What to pay and where, by payment method: rows of figures to copy, and what is said or pressed under them. */
  const TOPUP_FACTS = {
    card: () => [],
    gateway: (t) => [rowHtml({ title: "پرداخت از طریق", value: t.gateway_name || "درگاه", fact: true })],
    crypto: (t) => [
      t.crypto_amount && copyRow(`مقدار ${t.crypto_asset || ""}`.trim(), t.crypto_amount),
      rowHtml({ title: "ارز", value: `${t.crypto_asset || ""}${t.crypto_network ? "، شبکهٔ " + t.crypto_network : ""}`, fact: true }),
      copyRow("آدرس کیف پول", t.crypto_address || ""),
    ],
    psp: () => [],
  };

  function topupStepsHtml(t) {
    if (t.method === "gateway" && t.gateway_link) {
      return `<button type="button" class="btn block${t.needs_receipt ? " ghost" : ""}" data-action="open-topup-link">${icon("external", 18)}ورود به ${esc(t.gateway_name || "درگاه")}</button>`;
    }
    if (t.method === "crypto" && t.crypto_amount && t.crypto_quote_expires_at) {
      return `<p class="foot">این مقدار تا ${esc(core.formatDateTime(t.crypto_quote_expires_at))} معتبر است؛ بعد از آن رسید با نرخ جدید بررسی می‌شود.</p>`;
    }
    if (t.method !== "psp") return "";
    return `${t.checkout_url
      ? '<button type="button" class="btn block" data-action="open-topup-link">' + icon("external", 18) + "ورود به درگاه پرداخت</button>"
      : errorHtml("لینک درگاه آماده نشد؛ دوباره تلاش کنید.")}
      ${t.atlas_receipt_url ? '<button type="button" class="btn block ghost" data-action="atlas-receipt">' + icon("receipt", 18) + "ارسال رسید</button>" : ""}
      ${t.settlement_id ? `<button type="button" class="btn block ghost" data-action="check-topup" data-id="${Number(t.settlement_id) || 0}">${icon("refresh", 18)}بررسی پرداخت</button>` : ""}
      <p class="foot">پس از پرداخت، کیف پول خودکار شارژ می‌شود؛ اگر برنگشتید «بررسی پرداخت» را بزنید.</p>`;
  }

  function topupPayHtml(t) {
    const facts = TOPUP_FACTS[t.method] ? TOPUP_FACTS[t.method](t) : [];
    const card = t.method === "card" ? bankCardHtml(t.card_number, t.card_holder) : bankCardHtml(t.atlas_card);
    return `${card}${listHtml("", [
      rowHtml({ title: "مبلغ", valueHtml: moneyHtml(t.atlas_total || t.amount), fact: true }), ...facts,
      rowHtml({ title: "شمارهٔ پرداخت", value: num(t.payment_id), fact: true }),
    ], "مشخصات پرداخت")}
      ${topupStepsHtml(t)}
      ${t.note ? `<p class="foot pre-line">${esc(t.note)}</p>` : ""}
      ${t.needs_receipt ? receiptFormHtml(t.payment_id, t.receipt_mode) : ""}`;
  }

  function recentTopupsHtml(rows, cardMode) {
    if (!rows || !rows.length) return "";
    return listHtml("شارژهای اخیر", rows.map((r) => {
      const state = r.waiting_receipt || r.status === "approved" ? "" : badge(r.status_fa, TOPUP_STATUS_TONES[r.status] || "warn");
      const when = esc(core.formatDateTime(r.created_at));
      if (!r.waiting_receipt) return rowHtml({ title: "شارژ کیف پول", subHtml: state ? `${state} · ${when}` : when, valueHtml: moneyHtml(r.amount) });
      return rowHtml({
        title: "ارسال رسید", subHtml: `${badge("منتظر رسید شما", "warn")} · ${when}`, valueHtml: moneyHtml(r.amount),
        action: "topup-receipt", attrs: { id: Number(r.id) || 0, mode: r.method === "card" ? cardMode || "photo" : "photo" },
      });
    }));
  }

  // For staff an open ticket is work; an answered one is not.
  const DESK_TONES = { open: "warn" };
  const TICKET_TONES = { open: "", answered: "ok", closed: "" };

  /** The shop's frequent questions as an accordion; answers are plain text from the server. */
  function faqHtml(items) {
    if (!items || !items.length) return "";
    return listHtml("سؤال‌های پرتکرار", items.map((q) => `<details class="faq-item">
        <summary class="list-row"><span class="row-text"><span class="row-title">${esc(q.question)}</span></span>${icon("chevron", 16)}</summary>
        <p class="faq-answer pre-line">${esc(q.answer)}</p>
      </details>`));
  }

  function supportHtml(data) {
    const contacts = (data && data.contacts) || [];
    const tickets = (data && data.tickets) || [];
    const open = data.accepts_new !== false;
    const intro = `${data.text ? `<p class="lead pre-line">${esc(data.text)}</p>` : ""}${open
      ? '<button type="button" class="btn block" data-action="ticket-new">' + icon("plus", 18) + "تیکت جدید</button>"
      : '<p class="lead">ثبت تیکت تازه فعلاً بسته است؛ از راه‌های ارتباطی زیر استفاده کنید.</p>'}`;
    const rows = tickets.map((t) => {
      const state = t.has_new_answer ? badge("پاسخ تازه", "ok") : badge(t.status_fa, TICKET_TONES[t.status] || "");
      return rowHtml({ title: t.subject, subHtml: `${state} · <bdi>#${esc(num(t.id))}</bdi>`, value: "", action: "open-ticket", attrs: { id: Number(t.id) || 0 } });
    });
    return `${faqHtml(data && data.faq)}
      <section class="group" aria-label="پشتیبانی">${intro}</section>
      ${rows.length ? listHtml("تیکت‌های من", rows) : groupHtml("تیکت‌های من", emptyHtml("chat", "هنوز تیکتی ندارید."))}
      ${listHtml("راه‌های دیگر", [
        ...contacts.map((c, i) => rowHtml({ title: `گفتگو با ${c.title}`, action: "open-contact", attrs: { index: i } })),
        rowHtml({ title: "وضعیت سرورها", action: "goto", attrs: { view: "servers" } })])}`;
  }

  const DESK_TABS = [["waiting", "منتظر پاسخ"], ["answered", "پاسخ‌داده‌شده"]];

  /** One part of the desk's tickets, in the panel's row: who, about what, when and where it stands. */
  function deskListHtml(items, hasMore, tab, total) {
    const [, label] = DESK_TABS.find(([id]) => id === tab) || DESK_TABS[0];
    const line = countLineHtml(total ? `${num(total)} تیکت` : "", toolHtml(label, "desk-filter", { iconName: "filter" }));
    if (!items || !items.length) {
      return `<div class="group">${line}${emptyHtml(tab === "answered" ? "ticket" : ["check", "green"], tab === "answered" ? "تیکت پاسخ‌داده‌ای باز نیست." : "تیکتی منتظر پاسخ نیست.")}</div>`;
    }
    const rows = items.map((t) => rowHtml({
      title: t.customer, dir: "auto", tagsHtml: tagsHtml(t.tags), sub: t.subject,
      valueHtml: t.updated_at ? `<span class="row-when">${esc(core.formatDateTime(t.updated_at))}</span>` : "", word: t.status_fa, wordTone: DESK_TONES[t.status] || "",
      action: "open-desk-ticket", attrs: { id: Number(t.id) || 0 },
    }));
    return `<div class="group">${line}${listHtml("", rows, "تیکت‌ها")}</div>
      ${hasMore ? '<button type="button" class="btn ghost block" data-action="desk-more">' + icon("more", 18) + 'تیکت‌های قدیمی‌تر</button>' : ""}`;
  }

  function deskFilterHtml(tab) {
    return choicesHtml("", DESK_TABS.map(([id, label]) => ({ id, label })), tab, "desk-tab");
  }

  /** What the talk is about and where it stands; ``customer`` is for staff. */
  function ticketFactsHtml(t, customer) {
    return listHtml("", [
      rowHtml({ title: "موضوع", valueHtml: `<bdi dir="auto">${esc(t.subject)}</bdi>`, fact: true }),
      customer && rowHtml({ title: "مشتری", valueHtml: `<bdi dir="auto">${esc(customer)}</bdi>`, fact: true }),
      rowHtml({ title: "وضعیت", word: t.status_fa, wordTone: (customer ? DESK_TONES : TICKET_TONES)[t.status] || "", fact: true }),
    ], "مشخصات تیکت");
  }

  function deskBubbleHtml(m) {
    const who = m.internal ? "یادداشت داخلی" : m.from_staff ? "پشتیبانی" : "مشتری";
    const cls = m.internal ? " is-staff is-note" : m.from_staff ? " is-staff" : " is-mine";
    return `<li class="bubble${cls}"><span class="bubble-who muted sm">${who}، ${esc(core.formatDateTime(m.created_at))}</span>
      <p class="pre-line">${esc(m.body)}</p>${m.attachment ? '<span class="muted sm">پیوست در ربات یا پنل دیده می‌شود</span>' : ""}</li>`;
  }

  /** A desk ticket: the thread, canned replies that fill the box, one primary «ارسال پاسخ», and closing as a row below. */
  function deskThreadHtml(t) {
    const id = Number(t.id) || 0;
    const canned = (t.canned || []).filter((c) => c && c.title);
    const head = `${ticketFactsHtml(t, t.customer)}
      <ol class="thread" aria-label="پیام‌ها">${(t.messages || []).map(deskBubbleHtml).join("")}</ol>`;
    if (t.is_closed) return head + '<p class="muted sm center">این تیکت بسته شده است.</p>';
    return head + `<form class="ticket-form" data-form="desk-reply" data-id="${id}">
        ${canned.length ? `<div class="canned-list" aria-label="پاسخ‌های آماده">${canned.map((c, i) =>
          `<button type="button" class="btn ghost" data-action="desk-canned" data-index="${i}">${icon("chat", 18)}${esc(c.title)}</button>`).join("")}</div>` : ""}
        <label class="form-field"><span class="visually-hidden">پاسخ</span><textarea name="body" rows="4" maxlength="${limitOf(t.reply_max, 3500)}" placeholder="پاسخ خود را بنویسید" aria-describedby="desk-format-${id}"></textarea></label>
        <p class="muted sm" id="desk-format-${id}"><span dir="ltr">**پررنگ**</span>، <span dir="ltr">__کج__</span> و <span dir="ltr">[متن](https://…)</span> در تلگرام قالب‌بندی می‌شوند.</p>
        <button type="submit" class="btn block">${icon("send", 18)}ارسال پاسخ</button>
      </form>
      ${dangerButtonHtml("desk-close", id, "close", "بستن تیکت")}`;
  }

  /** Positive whole number or ``fallback``: the server's limit, the old default if it sent none. */
  function limitOf(value, fallback) {
    const n = Number(value);
    return Number.isInteger(n) && n > 0 ? n : fallback;
  }

  /**
   * ``limits``: the support payload's ``subject_max``, ``subject_hint``, ``body_max`` and ``categories``.
   * The subject has no ``maxlength``: a longer one is refused with a message on submit, never cut silently.
   */
  function ticketNewFormHtml(limits) {
    const l = limits || {};
    const subjectMax = limitOf(l.subject_max, 30);
    const categories = Array.isArray(l.categories) ? l.categories : [];
    const categoryField = categories.length
      ? `<fieldset class="field-group"><legend>دسته</legend>${pickList("category", "دسته", categories.map((c, i) =>
        ({ value: Number(c.id) || 0, label: c.title, on: i === 0 })))}</fieldset>`
      : "";
    const subjectHint = l.subject_hint || `کوتاه بنویسید، حداکثر ${num(subjectMax)} حرف.`;
    return `<form class="ticket-form" data-form="ticket-new" data-subject-max="${subjectMax}">
      ${categoryField}
      <div class="form-card"><label class="form-field"><span>موضوع</span><input type="text" name="subject" autocomplete="off"><span class="muted sm">${esc(subjectHint)}</span></label>
      <label class="form-field"><span>متن پیام</span><textarea name="body" rows="5" maxlength="${limitOf(l.body_max, 2000)}"></textarea></label></div>
      <button type="submit" class="btn block">${icon("check", 18)}ثبت تیکت</button>
    </form>`;
  }

  /** A closed ticket takes a reply only when the desk still reopens it (``can_reply``). */
  function canReplyTicket(t) {
    return t.can_reply === undefined ? !t.is_closed : !!t.can_reply;
  }

  /** The customer's ticket: the thread, one primary «ارسال», and closing as a row below while it is open. */
  function ticketThreadHtml(t) {
    const id = Number(t.id) || 0;
    return `${ticketFactsHtml(t)}
      <ol class="thread" aria-label="پیام‌ها">${(t.messages || []).map((m) => `<li class="bubble${m.from_staff ? " is-staff" : " is-mine"}">
        <span class="bubble-who muted sm">${m.from_staff ? "پشتیبانی" : "شما"}، ${esc(core.formatDateTime(m.created_at))}</span>
        <p class="pre-line">${esc(m.body)}</p>${m.attachment ? '<span class="muted sm">پیوست در ربات فرستاده شد</span>' : ""}</li>`).join("")}</ol>
      ${!canReplyTicket(t)
        ? '<p class="muted sm center">این تیکت بسته شده است؛ برای ادامه، تیکت تازه بسازید.</p>'
        : `<form class="ticket-form" data-form="ticket-reply" data-id="${id}">
          ${t.is_closed ? '<p class="muted sm">پاسخ شما همین تیکت را دوباره باز می‌کند.</p>' : ""}
          <label class="form-field"><span class="visually-hidden">پاسخ شما</span><textarea name="body" rows="3" maxlength="${limitOf(t.body_max, 2000)}" placeholder="پاسخ خود را بنویسید"></textarea></label>
          <button type="submit" class="btn block">${icon("send", 18)}ارسال</button>
        </form>`}
      ${t.is_closed ? "" : dangerButtonHtml("ticket-close", id, "close", "بستن تیکت")}`;
  }

  /** ``previous`` is the tab just left; it settles back down while the new one rises. */
  function navHtml(nav, active, previous) {
    return (nav || []).map((item) => {
      const current = item.id === active;
      const leaving = !current && previous && item.id === previous;
      const cls = `nav-btn${current ? " is-active" : ""}${leaving ? " is-leaving" : ""}`;
      return `<button type="button" class="${cls}" data-action="goto" data-view="${esc(item.id)}"${current ? ' aria-current="page"' : ""}><span class="nav-icon">${icon(item.icon, 21)}</span><span class="nav-label">${esc(item.label)}</span>${countHtml(item.badge, "nav-count")}</button>`;
    }).join("");
  }

  function guideListHtml(guides, serviceId) {
    if (!guides || !guides.length) return emptyHtml("book", "هنوز آموزشی تعریف نشده است.");
    const sid = Number(serviceId) || 0;
    return `<p class="lead">برنامهٔ دستگاه خود را انتخاب کنید.</p>
      ${listHtml("", guides.map((g) => rowHtml({
        title: g.title, sub: g.media_count ? `${num(g.media_count)} عکس یا ویدیو` : "", action: "open-guide", attrs: { guide: g.id, id: sid },
      })), "برنامه‌ها")}`;
  }

  function guideHtml(guide, serviceId, canOpenSubscription) {
    const sid = Number(serviceId) || 0;
    return `<p class="pre-line">${esc(guide.body)}</p>
      <div class="btn-col">
        ${guide.opens_subscription && canOpenSubscription ? `<button type="button" class="btn block" data-action="open-link" data-id="${sid}">${icon("link", 18)}افزودن اشتراک به برنامه</button>` : ""}
        ${(guide.links || []).map((link, i) => `<button type="button" class="btn ghost block" data-action="open-guide-link" data-guide="${esc(guide.id)}" data-index="${i}">${icon("external", 18)}${esc(link.label)}</button>`).join("")}
        ${guide.media_count ? `<button type="button" class="btn ghost block" data-action="send-guide" data-guide="${esc(guide.id)}">${icon("send", 18)}ارسال آموزش کامل با عکس و ویدیو در ربات</button>` : ""}
        <button type="button" class="btn ghost block" data-action="guides" data-id="${sid}">${icon("back", 16)} همهٔ آموزش‌ها</button>
      </div>`;
  }

  /* ---------- club: points, invites, rewards ---------- */

  function pointsText(value) {
    return `${num(value)} امتیاز`;
  }

  function rewardValueText(r) {
    const value = Number(r.value) || 0;
    if (r.type === "traffic_gb") return `${num(value)} گیگ ترافیک`;
    if (r.type === "time_days") return `${num(value)} روز اعتبار`;
    if (r.type === "wallet_credit") return `${money(value)} اعتبار کیف پول`;
    if (r.type === "discount_percent") return `${num(value)}٪ تخفیف`;
    if (r.type === "service_plan") return r.plan_name ? `سرویس ${r.plan_name}` : (r.type_label || "");
    return r.type_label || "";
  }

  /** The reward's amount alone («۵ گیگ», «۵۰,۰۰۰ تومان»): its name already says what it is. */
  function rewardAmountText(r) {
    const value = Number(r.value) || 0;
    if (r.type === "traffic_gb") return `${num(value)} گیگ`;
    if (r.type === "time_days") return `${num(value)} روز`;
    if (r.type === "wallet_credit") return money(value);
    if (r.type === "discount_percent") return `${num(value)}٪`;
    if (r.type === "service_plan") return r.plan_name || r.type_label || "";
    return r.type_label || "";
  }

  /** How far the points are from the cheapest reward they do not reach yet. */
  function nextRewardHtml(club) {
    const points = Number(club.points) || 0;
    const next = (club.rewards || []).filter((r) => Number(r.cost) > points).sort((a, b) => a.cost - b.cost)[0];
    return next ? leftBarHtml("تا جایزهٔ بعدی", `${num(next.cost - points)} امتیاز مانده`, (100 * points) / next.cost) : "";
  }

  function clubPointsHtml(club) {
    const tier = club.tier || {};
    const line = [tier.name && `سطح ${tier.name}`, tier.points_to_next != null && `${pointsText(tier.points_to_next)} تا سطح بعد`,
      Number(club.month_points) > 0 && `${pointsText(club.month_points)} در این ماه`].filter(Boolean).join(" · ");
    return headlineHtml({ label: "امتیاز شما", value: num(club.points), sub: line, footer: nextRewardHtml(club) });
  }

  function clubReferralHtml(ref) {
    const r = ref || {};
    const link = core.safeUrl(r.link);
    const share = link ? '<button type="button" class="btn block" data-action="share-invite">' + icon("share", 18) + "ارسال لینک برای دوستان</button>" : "";
    return groupHtml("دعوت دوستان", `<div class="card list-card">
      ${link ? copyRow("لینک دعوت", link) : ""}
      ${r.code ? copyRow("کد دعوت", r.code) : ""}
      ${rowHtml({ title: "دعوت‌های موفق", value: num(r.invited), fact: true })}
      ${rowHtml({ title: "امتیاز از دعوت", value: num(r.earned_points), fact: true })}
      </div>${share}`);
  }

  /** A reward's row is its button; one the points do not reach yet only says so. */
  function clubRewardsHtml(rewards) {
    const rows = (rewards || []).map((r) => rowHtml({
      title: r.name,
      subHtml: `<bdi>${esc(rewardAmountText(r))}</bdi>${r.affordable ? "" : ` · ${badge("امتیاز کافی نیست")}`}${r.description ? `<br><span class="pre-line">${esc(r.description)}</span>` : ""}`,
      valueHtml: figureHtml(num(r.cost), "امتیاز"),
      ...(r.affordable ? { action: "redeem-reward", attrs: { id: Number(r.id) || 0 } } : {}),
    }));
    return rows.length ? listHtml("جوایز", rows) : "";
  }

  function discountLimitText(d) {
    const parts = [`${num(d.percent)}٪ تخفیف`];
    if (Number(d.min_purchase) > 0) parts.push(`خرید از ${money(d.min_purchase)}`);
    if (d.max_discount != null) parts.push(`حداکثر ${money(d.max_discount)}`);
    if (d.expires_at) parts.push(`تا ${core.formatDateTime(d.expires_at)}`);
    return parts.join(" · ");
  }

  function clubDiscountsHtml(discounts) {
    const rows = discounts || [];
    if (!rows.length) return "";
    return groupHtml("کدهای تخفیف من", `<div class="card list-card">${rows.map((d) => copyRow(discountLimitText(d), d.code)).join("")}</div>
      <p class="foot">هنگام خرید سرویس، کد را در بخش «کد تخفیف» وارد کنید.</p>`);
  }

  function pointsHistoryRowsHtml(items) {
    return (items || []).map((t) => rowHtml({
      title: t.label || "امتیاز", sub: core.formatDateTime(t.created_at),
      valueHtml: signedHtml(t.amount, "", ["دریافت", "مصرف"]), valueTone: Number(t.amount) > 0 ? "ok" : "",
    }));
  }

  function clubHistoryHtml(items, hasMore) {
    if (!items || !items.length) return "";
    return listHtml("تاریخچهٔ امتیاز", pointsHistoryRowsHtml(items))
      + (hasMore ? '<button type="button" class="btn ghost block" data-action="club-history-more">' + icon("more", 18) + "موارد بیشتر</button>" : "");
  }

  /** What a spin costs now and how far today's allowance went, as short facts under the wheel. */
  function wheelFacts(w) {
    const facts = [];
    if (Number(w.free_spins_left) > 0) facts.push(`${num(w.free_spins_left)} چرخش رایگان دارید`);
    else {
      if (Number(w.free_spins_daily) > 0) facts.push("چرخش رایگان امروز را زده‌اید");
      facts.push(Number(w.spin_cost) > 0 ? `هر چرخش ${num(w.spin_cost)} امتیاز · امتیاز شما ${num(w.points)}` : "چرخش رایگان است");
    }
    if (Number(w.daily_limit) > 0) facts.push(`امروز ${num(w.spins_today)} از ${num(w.daily_limit)} چرخش`);
    if (Number(w.min_wallet) > 0) facts.push(`حداقل موجودی ${money(w.min_wallet)} · موجودی شما ${money(w.wallet)}`);
    return facts;
  }

  /** The centre of the wheel is its spin button: a circle, and the only control of the card. */
  function wheelHubHtml(canSpin) {
    return canSpin
      ? `<button type="button" class="wheel-hub is-ready" data-action="wheel-spin" aria-label="چرخاندن گردونه">${icon("gift", 20)}<span>بچرخان</span></button>`
      : `<button type="button" class="wheel-hub" disabled aria-label="چرخش الان ممکن نیست">${icon("clock", 20)}</button>`;
  }

  function wheelStageHtml(segments, w, winId) {
    return `<div class="wheel-stage${w.can_spin ? " can-spin" : ""}">${root.PGWheel.faceHtml(segments, winId)}${wheelHubHtml(w.can_spin)}</div>`;
  }

  /** The wheel: the drawn wheel (or the prize list when it is too big to draw), its facts, and why it cannot spin. */
  /** ``opts.titled: false`` drops the card title where the screen already shows it (the wheel screen). */
  function wheelCardHtml(data, opts) {
    const titled = !opts || opts.titled !== false;
    const w = data && data.wheel;
    if (!w || !w.enabled) return "";
    const segments = ((data && data.segments) || []).filter((seg) => seg && seg.id != null);
    const prizes = ((data && data.prizes) || []).filter(Boolean);
    const drawn = segments.length > 0;
    const prizeList = prizes.length ? `<div class="prize-list" aria-label="جایزه‌ها">${prizes.map((p) => `<span class="chip-word">${esc(faDigits(p))}</span>`).join("")}</div>` : "";
    const spinButton = !drawn && w.can_spin ? '<button type="button" class="btn ghost block" data-action="wheel-spin">' + icon("wheel", 18) + 'بچرخان</button>' : "";
    const blocked = w.can_spin ? "" : `<p role="status">${badge(w.block_reason || "الان امکان چرخش نیست.", "warn")}</p>`;
    return groupHtml(titled ? "گردونه شانس" : "", `<div class="card wheel-card">
      ${drawn ? wheelStageHtml(segments, w, data.last_prize_id) : prizeList}
      <div class="wheel-facts">${wheelFacts(w).map((fact) => `<p>${esc(fact)}</p>`).join("")}${blocked}</div>
      ${spinButton}
    </div>`, "گردونه شانس");
  }

  /** The turn (degrees) that brings segment ``index`` of ``count`` under the pointer, after whole turns past ``current``. */
  function wheelTurnFor(index, count, current, offset) {
    const step = 360 / count;
    const centre = index * step + step / 2 + (Number(offset) || 0) * step * 0.35;
    const target = ((360 - centre) % 360 + 360) % 360;
    const base = Math.ceil((Number(current) || 0) / 360) * 360;
    return base + 5 * 360 + target;
  }

  // Sparks thrown out of a won prize's mark; miniapp.css gives each its own angle.
  const RESULT_SPARKS = 8;

  function resultMarkHtml(won) {
    const sparks = won
      ? '<span class="result-spark"></span>'.repeat(RESULT_SPARKS)
      : "";
    return `<span class="result-mark" aria-hidden="true"><span class="result-ring"></span><span class="result-ring is-late"></span>${sparks}
      <span class="result-icon">${icon(won ? "gift" : "close", 30)}</span></span>`;
  }

  /** The cost line of a spin result. */
  function spinCostText(res) {
    return res.used_free_spin ? "چرخش رایگان" : Number(res.cost_points) > 0 ? `${num(res.cost_points)} امتیاز` : "رایگان";
  }

  /**
   * The result popup's body: a green mark for a prize, red for none, the prize and its cost, and the
   * one next step that fits (copy the code, find the gift, spin the won spin). ``wheel`` is the wheel
   * the server returned with the result; «دوباره بچرخان» shows only while it can spin.
   */
  // A gift settled from the popup reports in its tone; ``unknown`` means the answer was lost on the way.
  const WHEEL_GIFT_DONE = { applied: "is-ok", review: "is-warn", unknown: "is-warn" };
  const WHEEL_GIFT_KEPT = "هدیه در «هدیه‌های من» در صفحهٔ باشگاه می‌ماند.";

  function isServicePrize(r) {
    return !!r && r.prize_type === "service_plan";
  }

  /** True while the popup itself still offers a step for the won gift: claiming it, or putting it on a service. */
  function wheelGiftPending(r, g) {
    if (!r || !r.gift_id || !g || WHEEL_GIFT_DONE[g.status]) return false;
    return isServicePrize(r) || (g.status === "ready" && !!(g.services && g.services.length));
  }

  function wheelGiftNoticeHtml(tone, text) {
    return `<p class="notice ${tone} result-gift-note" role="status">${esc(faDigits(text))}</p>`;
  }

  function wheelGiftPickerHtml(g) {
    const picked = Number(g.picked) || 0;
    const options = pickRowsHtml(g.services.map((s) => ({ value: Number(s.id) || 0, label: s.name, dir: "ltr" })), picked,
      { action: "wheel-gift-pick", attr: "service" });
    return `<p class="muted sm">به کدام سرویس اضافه شود؟ بعد از اعمال، هدیه جابه‌جا نمی‌شود.</p>
      ${g.error ? wheelGiftNoticeHtml("is-danger", g.error) : ""}
      <div class="card list-card result-gift-list" role="radiogroup" aria-label="سرویس‌ها">${options}</div>
      <button type="button" class="btn block" data-action="wheel-gift-apply"${picked ? "" : " disabled"}>${icon("check", 18)}اعمال روی سرویس</button>`;
  }

  /** The won gift's own step inside the popup: a service picker for volume and days, a claim for a plan. */
  function wheelGiftHtml(r, g) {
    if (!r || !r.gift) return "";
    if (!r.gift_id || !g || g.status === "error") return `<p class="muted sm">${WHEEL_GIFT_KEPT}</p>`;
    if (WHEEL_GIFT_DONE[g.status]) return wheelGiftNoticeHtml(WHEEL_GIFT_DONE[g.status], g.message);
    if (isServicePrize(r)) {
      return `${g.error ? wheelGiftNoticeHtml("is-danger", g.error) : ""}
        <p class="muted sm">یک سرویس تازه از این پلن برایتان ساخته می‌شود.</p>
        <button type="button" class="btn block" data-action="wheel-gift-claim">${icon("gift", 18)}دریافت سرویس</button>`;
    }
    if (g.status === "loading") return loadingHtml(1);
    if (!g.services || !g.services.length) {
      return `<p class="muted sm">سرویسی ندارید که این هدیه را بپذیرد (سرویس فعال با حجم و زمان محدود). ${WHEEL_GIFT_KEPT}</p>`;
    }
    return wheelGiftPickerHtml(g);
  }

  /** ``gift`` is the popup's own state of a won volume, days or plan gift; leave it out for any other prize. */
  function wheelResultHtml(r, wheel, gift) {
    const res = r || {};
    const won = !!res.won;
    const eyebrow = won ? "تبریک، برنده شدید" : "بدون جایزه";
    const title = won ? (res.prize_label || "جایزه") : "این بار جایزه‌ای نبود";
    const chips = (won && res.type_label ? badge(res.type_label) : "") + badge("هزینه: " + spinCostText(res));
    const pending = wheelGiftPending(res, gift);
    const again = !pending && res.prize_type === "free_spin" && wheel && wheel.can_spin
      ? '<button type="button" class="btn block" data-action="wheel-spin-again">' + icon("refresh", 18) + 'دوباره بچرخان</button>' : "";
    const label = pending ? "بعداً" : (won ? "عالی" : "باشه");
    const close = `<button type="button" class="btn ${again || pending || !won ? "ghost " : ""}block" data-action="close-sheet">${icon(pending ? "clock" : "check", 18)}${label}</button>`;
    return `<div class="result-pop" role="status">${resultMarkHtml(won)}
        <span class="result-eyebrow">${eyebrow}</span>
        <strong class="result-title">${esc(faDigits(title))}</strong>
        <span class="result-chips">${chips}</span></div>
      ${res.discount_code ? rewardCodeHtml(res.discount_code, res.prize_type === "discount_percent" ? res.prize_value : 0) : ""}
      ${wheelGiftHtml(res, gift)}
      ${again}${close}`;
  }

  function cashbackOfferText(o) {
    const events = o.events && o.events.length ? " برای " + o.events.join(" و ") : "";
    const value = o.percent != null ? `${num(Number(o.percent).toFixed(2).replace(/\.?0+$/, ""))}٪` : money(o.fixed_amount);
    const parts = [o.gift ? `${faDigits(o.gift)} هدیه${events}` : `${value} کش‌بک${events}`];
    if (o.max_per_order != null) parts.push(`تا سقف ${money(o.max_per_order)}`);
    if (Number(o.min_order_amount) > 0) parts.push(`از خرید ${money(o.min_order_amount)} به بالا`);
    if (o.first_purchase_only) parts.push("فقط اولین خرید");
    const until = core.formatDate(o.ends_at);
    if (until) parts.push(`تا ${until}`);
    return parts.join("، ");
  }

  /** Cashback offers running now and the customer's cashback still on its way; nothing when both are empty. */
  function cashbackCardHtml(c) {
    if (!c || !c.enabled) return "";
    const offers = c.offers || [];
    const pending = c.pending || [];
    if (!offers.length && !pending.length) return "";
    return listHtml("کش‌بک", [
      ...offers.map((o) => rowHtml({ title: o.name, sub: cashbackOfferText(o) })),
      pending.length && rowHtml({ title: "در راه کیف پول شما", sub: "بعد از پایان مهلت بررسی به موجودی اضافه می‌شود.", valueHtml: moneyHtml(c.pending_total) }),
      ...pending.map((p) => rowHtml({
        title: faDigits(p.label), sub: p.available_at ? `از ${core.formatDate(p.available_at)}` : "", valueHtml: moneyHtml(p.amount) })),
    ]);
  }

  function giftDetailText(g) {
    const until = core.formatDate(g.expires_at);
    const from = core.formatDate(g.available_at);
    if (g.status === "available") return until ? `مهلت استفاده تا ${until}` : "";
    if (g.status === "pending") return from ? `قابل استفاده از ${from}` : "";
    return "";
  }

  /**
   * The customer's invite gifts of volume or days; nothing while there are none. A touch uses a gift that is ready:
   * a service gift is received as a new service, a volume or days gift goes on a chosen service.
   */
  function giftsCardHtml(data) {
    const gifts = (data && data.gifts) || [];
    return listHtml("هدیه‌های من", gifts.map((g) => {
      const ready = g.status === "available";
      return rowHtml({
        title: faDigits(g.label), sub: [g.source, giftDetailText(g)].filter(Boolean).join(" · "),
        word: ready ? (g.is_service ? "دریافت" : "استفاده") : g.status_label, wordTone: ready ? "ok" : GIFT_TONES[g.status],
        ...(ready ? { action: g.is_service ? "claim-gift" : "use-gift", attrs: { id: Number(g.id) || 0 } } : {}),
      });
    }));
  }

  const GIFT_TONES = { applying: "warn", review: "warn" };

  /** Which service the gift goes on; a confirmation follows the tap. */
  function giftServicePickerHtml(gift, services) {
    if (!services || !services.length) {
      return emptyHtml("svc", `سرویسی ندارید که این هدیه را بپذیرد (سرویس فعال با حجم و زمان محدود). تا ${core.formatDate(gift.expires_at) || "پایان مهلت"} فرصت دارید.`);
    }
    return `<p class="muted sm"><bdi>${esc(faDigits(gift.label))}</bdi> به کدام سرویس اضافه شود؟ بعد از اعمال، هدیه جابه‌جا نمی‌شود.</p>
      <div class="plan-list">${services.map((s) => `<button type="button" class="plan-option" data-action="apply-gift" data-id="${Number(gift.id) || 0}" data-service="${Number(s.id) || 0}">
        <span class="plan-meta"><strong dir="ltr">${esc(s.name)}</strong></span>${icon("chevron", 16)}
      </button>`).join("")}</div>`;
  }

  const SERVER_TONES = { healthy: "ok", degraded: "warn", down: "danger" };

  /** Published server checks, as the shop's staff chose to show them; never a probe started from here. */
  function serversHtml(items, hasMore) {
    if (!items || !items.length) return emptyHtml("activity", "وضعیت سرورها هنوز منتشر نشده است.");
    const rows = items.map((s) => rowHtml({
      title: s.name, dir: "auto", word: s.label || "نامعلوم", wordTone: SERVER_TONES[s.status],
      sub: (s.checked_at ? `آخرین بررسی ${core.formatDateTime(s.checked_at)}` : "هنوز بررسی نشده") + (s.stale ? " · ممکن است قدیمی باشد" : ""),
    }));
    return `${listHtml("", rows, "وضعیت سرورها")}
      ${hasMore ? '<button type="button" class="btn ghost block" data-action="servers-more">' + icon("more", 18) + 'سرورهای بیشتر</button>' : ""}`;
  }

  /**
   * ``wheelHtml`` and ``giftsHtml`` are cards the caller draws from their own requests; ``giftCode`` adds the row that
   * takes a gift code, where this Mini App accepts codes.
   */
  function clubHtml(club, history, wheelHtml, giftsHtml, { giftCode } = {}) {
    const code = giftCode ? listHtml("", [rowHtml({ title: "ثبت کد هدیه", action: "gift-code" })], "کد هدیه") : "";
    if (!club.enabled) {
      return clubReferralHtml(club.referral) + (giftsHtml || "") + code + '<p class="lead">امتیاز و جوایز فعلاً خاموش است.</p>';
    }
    return clubPointsHtml(club) + (giftsHtml || "") + (wheelHtml || "") + clubRewardsHtml(club.rewards) + clubDiscountsHtml(club.discounts)
      + code + clubReferralHtml(club.referral) + clubHistoryHtml(history.items, history.hasMore);
  }

  function rewardCodeHtml(code, percent) {
    return `${codeTicketHtml(code, percent)}<p class="foot">هنگام خرید سرویس، کد را در بخش «کد تخفیف» وارد کنید.</p>`;
  }

  function rewardServicePickerHtml(reward, services) {
    if (!services || !services.length) return emptyHtml("svc", "برای این جایزه سرویس فعالی ندارید.");
    return `<p class="muted sm">${esc(rewardValueText(reward))} به کدام سرویس اضافه شود؟ هزینه: ${esc(pointsText(reward.cost))}</p>
      <div class="plan-list">${services.map((s) => `<button type="button" class="plan-option" data-action="redeem-reward-service" data-id="${Number(reward.id) || 0}" data-service="${Number(s.id) || 0}">
        <span class="plan-meta"><strong dir="ltr">${esc(s.name)}</strong></span>${icon("chevron", 16)}
      </button>`).join("")}</div>`;
  }

  /* ---------- receipt review ---------- */

  function reviewKindText(item) {
    if (item.kind === "topup") return "شارژ کیف پول";
    return item.plan_name ? `خرید «${item.plan_name}»` : "خرید سرویس";
  }

  /** Sheet body for one receipt; ``imageUrl`` is a blob: URL made by the app, or "" while loading. */
  function reviewSheetHtml(item, imageUrl, imageError) {
    const id = Number(item.id) || 0;
    const photo = imageUrl && /^blob:/.test(imageUrl)
      ? `<img class="receipt-photo" src="${esc(imageUrl)}" alt="تصویر رسید پرداخت #${esc(num(id))}">`
      : imageError ? `<p class="muted sm">${esc(imageError)}</p>` : loadingHtml(1);
    const texts = (item.texts || []).map((text) => `<p class="receipt-text pre-line" dir="auto">${esc(text)}</p>`).join("");
    return `${item.has_photo === false ? '<p class="muted sm">این رسید عکس ندارد؛ واریز را در حساب بانک ببینید.</p>' : photo}${texts}
      ${listHtml("", [
        item.payer && rowHtml({ title: "مشتری", valueHtml: `<bdi>${esc(item.payer)}</bdi>`, fact: true, ...(item.customer_id ? { action: "staff-customer", attrs: { id: Number(item.customer_id) || 0 } } : {}) }),
        rowHtml({ title: "مبلغ", valueHtml: moneyHtml(item.amount), word: item.same_amount ? "هم‌مبلغ با یک پرداخت دیگر" : "", wordTone: "warn", fact: true }),
        rowHtml({ title: "بابت", value: item.kind === "topup" ? reviewKindText(item) : item.plan_name || reviewKindText(item), fact: true }),
        rowHtml({ title: "زمان", value: core.formatMoment(item.created_at), fact: true }),
        item.trust && rowHtml({ title: "اعتماد مشتری", value: `${num(item.trust.score)} از ${num(100)}، ${item.trust.label}`, fact: true }),
      ], "مشخصات رسید")}
      <div class="btn-row">
        <button type="button" class="btn" data-action="review-approve" data-id="${id}">${icon("check", 18)}تأیید</button>
        <button type="button" class="btn is-soft-danger" data-action="review-reject" data-id="${id}">${icon("close", 18)}رد</button>
      </div>`;
  }

  /** The reasons a reviewer can reject receipt ``id`` with; the customer reads the second line. */
  function rejectReasonsHtml(id, reasons) {
    if (!reasons || !reasons.length) return emptyHtml("receipt", "دلیلی برای رد تعریف نشده است.");
    return `<p class="muted sm">دلیل را انتخاب کنید؛ خط دوم هر دلیل برای مشتری فرستاده می‌شود.</p>
      <div class="plan-list">${reasons.map((r) => `<button type="button" class="plan-option" data-action="review-reject-with" data-id="${Number(id) || 0}" data-ref="${esc(r.ref)}">
        <span class="plan-meta"><strong dir="auto">${esc(r.title)}</strong><span class="muted sm" dir="auto">${esc(r.customer_text)}</span></span>${icon("chevron", 16)}
      </button>`).join("")}</div>`;
  }

  function loadingHtml(rows) {
    return `<div class="card list-card loading" aria-busy="true" aria-label="در حال بارگذاری">${'<div class="skeleton"><i></i><i></i></div>'.repeat(Number(rows) || 3)}</div>`;
  }

  /** ``tile``: the icon of what is missing, in the colour that section has everywhere, or [icon, colour]; ``hint``: what to do. */
  function emptyHtml(tile, message, cta, hint) {
    const more = hint ? `<p class="muted sm">${esc(hint)}</p>` : "";
    return `<div class="empty">${tileHtml(tile)}<p>${esc(message)}</p>${more}${cta ? emptyCtaHtml(cta) : ""}</div>`;
  }

  /** ``cta``: a view of the app, or with ``path`` a page of the web panel. */
  function emptyCtaHtml(cta) {
    const target = cta.path ? `data-action="open-panel" data-path="${esc(cta.path)}"` : `data-action="goto" data-view="${esc(cta.view)}"`;
    return `<button type="button" class="btn" ${target}>${icon(cta.icon || "next", 18)}${esc(cta.label)}</button>`;
  }

  /** ``opts.label`` renames the action button; ``opts.code`` is shown small for support. */
  function errorHtml(message, retry, opts) {
    const o = opts || {};
    const label = o.label || "دوباره";
    const button = retry ? `<button type="button" class="btn ghost sm" data-action="${esc(retry)}">${icon("refresh", 16)}${esc(label)}</button>` : "";
    const code = o.code ? `<p class="error-code" dir="ltr">${esc(o.code)}</p>` : "";
    return `<div class="error-box${noteLength(message, button)}" role="alert"><div class="note-text"><p>${esc(message)}</p>${code}</div>${button}</div>`;
  }

  /* ---------- reseller subscription ---------- */

  function capacityText(base, extra, unit) {
    return base || extra ? `${num(base + extra)} ${unit}${extra ? ` (${num(extra)} اضافه)` : ""}` : "نامحدود";
  }

  function resellerStatusCardHtml(d) {
    const isActive = d.status === "active" && !d.unavailable;
    const left = d.days_left === null || d.days_left === undefined ? "بدون پایان" : `${num(d.days_left)} روز`;
    const u = d.usage;
    return whoHtml(d.plan_name || "بدون پلن", { subHtml: stateHtml(isActive ? "فعال" : "نیازمند تمدید", isActive ? "ok" : "warn") })
      + listHtml("ظرفیت", [
        rowHtml({ title: "زمان مانده", value: d.is_payg ? "پرداخت به‌ازای مصرف" : left, fact: true }),
        rowHtml({ title: "حجم", value: capacityText(d.base_gb, d.extra_gb, "گیگ"), fact: true }),
        rowHtml({ title: "کاربر", value: capacityText(d.base_users, d.extra_users, "کاربر"), fact: true }),
        rowHtml(u ? { title: "مصرف فعلی", value: `${num(u.used_gb)} گیگ · ${num(u.users)} کاربر`, fact: true }
          : { title: "مصرف فعلی", word: "از پنل خوانده نشد", wordTone: "warn", fact: true }),
      ], "وضعیت اشتراک");
  }

  function resellerPackLabel(p) {
    return [p.gb ? `+${num(p.gb)} گیگ` : "", p.users ? `+${num(p.users)} کاربر` : ""].filter(Boolean).join(" ");
  }

  function resellerPacksHtml(packs) {
    return listHtml("بسته‌های آماده", (packs || []).map((p) => rowHtml({
      title: p.name, sub: [resellerPackLabel(p), p.description].filter(Boolean).join(" · "), valueHtml: moneyHtml(p.price),
      action: "res-pack-buy", attrs: { pack: Number(p.id) || 0 },
    })));
  }

  function resellerUnitHtml(title, kind, unitLabel, offer) {
    if (!offer) return "";
    return listHtml(title, (offer.options || []).map((n) => rowHtml({
      title: `${num(n)} ${unitLabel}`, valueHtml: moneyHtml(Number(offer.unit_price) * Number(n)),
      action: "res-extra-buy", attrs: { kind, amount: Number(n) || 0 },
    })));
  }

  /** The way to another plan, and the plan already chosen for the next period with its way back. */
  function resellerChangeHtml(d) {
    const count = (d.plans || []).length;
    const next = d.waiting && rowHtml({
      title: `دورهٔ بعد: ${d.waiting.name}`, sub: d.waiting.error || "با پایان این دوره شروع می‌شود · برای لغو بزنید",
      valueHtml: moneyHtml(d.waiting.amount), action: "res-next-cancel",
    });
    return count || next ? listHtml("", [
      count && rowHtml({ title: "تغییر پلن", sub: `${num(count)} پلن دیگر`, tile: "swap", action: "res-plans" }), next,
    ], "تغییر پلن") : "";
  }

  /** What a usage-billed representative used and paid (``miniapp_payg_usage``); its own report and the owner's. */
  function usageReportHtml(d, own) {
    const cost = (one) => ({ valueHtml: moneyHtml(one.amount), sub: d.bills_usage ? one.traffic : "" });
    const hours = (d.hours || []).map((one) => rowHtml({ title: one.label, ...cost(one), fact: true }));
    const users = (d.top_users || []).map((one) => rowHtml({ title: one.username, dir: "ltr", value: one.used, fact: true }));
    return listHtml("", [
      rowHtml({ title: "موجودی کیف پول", valueHtml: moneyHtml(d.balance), fact: true }),
      d.time_left && rowHtml({ title: "با مصرف فعلی می‌ماند", value: d.time_left, fact: true }),
      d.cap && (own ? rowHtml({ title: "سقف مصرف", value: d.cap.text, action: "res-cap", wordTone: "danger" })
        : d.cap.gb && rowHtml({ title: "سقف مصرف", value: d.cap.text, sub: "برای برداشتن بزنید", action: "staff-cap-off" })),
      d.unbilled && rowHtml({ title: "مصرف کسرنشده", value: d.unbilled.text, sub: own ? "شارژ بعدی اول صرف همین می‌شود" : "برای بخشیدن بزنید",
        ...(own ? { fact: true } : { action: "staff-forgive" }) }),
    ], "موجودی")
      + listHtml("هزینه", (d.totals || []).map((one) => rowHtml({ title: one.label, ...cost(one), fact: true })))
      + (hours.length ? listHtml("ساعت به ساعت", hours) : `<p class="foot">در ۲۴ ساعت اخیر هزینه‌ای کم نشده است.</p>`)
      + (d.top_users === null ? `<p class="foot">کاربران پرمصرف: پاسارگارد جواب نداد.</p>` : listHtml("کاربران پرمصرف", users));
  }

  /** The representative's own usage cap: one tap for a usual size, a number for any other. */
  function usageCapHtml(cap) {
    return `<p class="muted sm">با پر شدن سقف، سرویس‌های شما قطع می‌شوند. شمارش از همین حالا و از صفر است.</p>`
      + listHtml("", (cap.choices || []).map((gb) => rowHtml({ title: `${num(gb)} گیگ`, action: "res-cap-set", attrs: { gb: Number(gb) || 0 } })), "سقف مصرف")
      + `<form class="code-form" data-form="res-cap">
      <label class="form-field"><span>مقدار دیگر (گیگ)</span>
        <input type="text" name="gb" maxlength="9" autocomplete="off" dir="ltr" inputmode="numeric" required></label>
      <button type="submit" class="btn block">${icon("check", 18)}ذخیره</button>
    </form>${cap.gb ? `<button type="button" class="btn ghost block" data-action="res-cap-off">برداشتن سقف</button>` : ""}`;
  }

  /** The reseller's own package: capacity, time, wallet, renewal and the packs they can buy. */
  function resellerSubscriptionHtml(d) {
    const notice = d.unavailable ? `<p class="lead" role="status">${badge(d.unavailable, "warn")}</p>` : "";
    const canRenew = d.renew_total !== null && d.renew_total !== undefined && !d.is_payg;
    const buttons = `<div class="btn-row">
      ${canRenew ? `<button type="button" class="btn" data-action="res-renew">${icon("refresh", 18)}تمدید</button>` : ""}
      <button type="button" class="btn${canRenew ? " ghost" : ""}" data-action="topup">${icon("plus", 18)}شارژ کیف پول</button></div>`;
    const note = canRenew ? "با تمدید، مدت پلن اضافه و مصرف خود ادمین صفر می‌شود؛ مصرف مشتریان شما دست‌نخورده می‌ماند." : "";
    const wallet = listHtml("", [
      rowHtml({ title: "کیف پول", valueHtml: moneyHtml(d.wallet), fact: true }),
      d.is_payg && rowHtml({ title: "گزارش مصرف", sub: "ساعت به ساعت و کاربران پرمصرف", tile: "chart", action: "res-usage" }),
      canRenew && rowHtml({ title: "مبلغ تمدید", valueHtml: moneyHtml(d.renew_total), fact: true }),
    ], "کیف پول");
    return resellerStatusCardHtml(d) + notice + `<div class="group">${buttons}${[note, d.renew_note].filter(Boolean).map((text) => `<p class="foot">${esc(text)}</p>`).join("")}</div>` + wallet
      + resellerChangeHtml(d) + resellerPacksHtml(d.packs) + resellerUnitHtml("حجم اضافه", "gb", "گیگ", d.unit_gb)
      + resellerUnitHtml("کاربر اضافه", "users", "کاربر", d.unit_users);
  }

  root.PGMini.render = Object.freeze({
    icon, badge, rowHtml, listHtml, groupHtml, moneyHtml, whoHtml, serviceState, timeLeft, serviceName, serviceRowHtml, serviceCardHtml,
    noteHtml, headHtml, headButtonHtml, tabsHtml, brandHeaderHtml, noticeBannerHtml, serviceDetailHtml, serviceNameFormHtml, freezeSheetHtml, transferSheetHtml, serviceImportFormHtml, safeTelegramLink, ordersHtml, planGroup, planTabs, planOptionsHtml, checkoutHtml, discountFormHtml, buyConfirmHtml, discountedCheckoutHtml,
    customKey, isCustomKey, customFieldRange, customRangeError, customSizeValue, stepCustomSize, customPlanFormHtml, customQuoteHtml, customPayState, customLowBalanceHtml, customCheckoutHtml,
    validServiceName, randomServiceName, giftFormHtml, renewChoicesHtml, renewCategoryHtml, planPickHtml, planWaysHtml, planChangeListHtml, planChangeWaysHtml, resellerPlansHtml, resellerPlanWaysHtml,
    renewPreviewHtml, addonPacksHtml, addonPreviewHtml, automationHtml, reservationHtml, reservationConfirmHtml, cancellationHtml, linkResetHtml, linkResetResultHtml, emergencyHtml, emergencyResultHtml, qrHtml, activityHtml,
    guideListHtml, guideHtml, rewardValueText, clubHtml, rewardCodeHtml, rewardServicePickerHtml, reviewKindText, reviewSheetHtml, copyFactHtml, serviceRingsHtml, serviceStateHtml, noteHtml, dangerButtonHtml, rejectReasonsHtml, supportHtml, wheelCardHtml, wheelResultHtml, wheelTurnFor, cashbackCardHtml, giftsCardHtml, giftServicePickerHtml, serversHtml, ticketNewFormHtml, ticketThreadHtml, deskListHtml, deskFilterHtml, deskThreadHtml, topupFormHtml, topupPayHtml, receiptFormHtml, recentTopupsHtml, navHtml, loadingHtml, emptyHtml,
    errorHtml, resellerSubscriptionHtml, usageReportHtml, usageCapHtml,
  });
})(typeof window === "object" ? window : globalThis);
