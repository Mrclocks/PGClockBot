/* The Mini App's customers for staff (docs/DESIGN_SYSTEM.md, «مینی‌اپ»): the list, one person's card, one service and the
   windows that change them. Pure functions that return escaped HTML; staff-desk.js loads the data and sends the forms. */
(function (root) {
  "use strict";

  const { core, rows, render: R } = root.PGMini;
  const { esc, num } = core;
  const { icon, rowHtml, listHtml, moneyHtml, tagsHtml, tagLineHtml, toolHtml, amountHtml } = rows;

  const REASON_MAX = 255;
  const MESSAGE_MAX = 2000;

  /* ---------- the list ---------- */

  function customerRow(c) {
    return rowHtml({
      title: c.name, dir: "auto", tagsHtml: tagsHtml(c.tags), sub: c.detail, valueHtml: amountHtml(c.amount, c.unit), valueTone: c.tone,
      action: "staff-customer", attrs: { id: Number(c.id) || 0 },
    });
  }

  function customerRowsHtml(items) {
    return listHtml("", (items || []).map(customerRow), "کاربران");
  }

  /* ---------- shared pieces of the windows ---------- */

  function whoLineHtml(name, tags, line) {
    return `<div class="who"><h3 class="who-name"><bdi dir="auto">${esc(name)}</bdi></h3>${tagLineHtml(tags)}${line ? `<p>${esc(line)}</p>` : ""}</div>`;
  }

  /** One text field of a form card. ``unit`` stands at its end; ``hint`` under it. */
  function fieldHtml({ name, label, value, unit, hint, numeric, max, placeholder, dir }) {
    const attrs = `name="${esc(name)}" maxlength="${Number(max) || 24}" autocomplete="off" value="${esc(value || "")}"${placeholder ? ` placeholder="${esc(placeholder)}"` : ""}`;
    const input = `<input type="text" ${attrs} data-input="staff-form"${numeric ? ' inputmode="numeric"' : ""} dir="${dir || (numeric ? "ltr" : "auto")}">`;
    return `<label class="form-field"><span>${esc(label)}</span>${unit ? `<span class="unit-field">${input}<small>${esc(unit)}</small></span>` : input}${hint ? `<span class="muted sm">${esc(hint)}</span>` : ""}</label>`;
  }

  function reasonFieldHtml(value, hint) {
    return fieldHtml({ name: "reason", label: "علت", value, max: REASON_MAX, hint: hint || "در گزارش کارها با نام شما ثبت می‌شود." });
  }

  const DIRECTIONS = [{ id: "credit", label: "افزایش" }, { id: "debit", label: "کاهش" }];

  /** The two ways a form can go, as tabs at its top; a touch draws the form again with the other one. */
  function modeTabsHtml(mode, modes = DIRECTIONS, label = "نوع تغییر") {
    return rows.tabsHtml(modes, mode, "staff-mode", label);
  }

  function checkHtml(name, label, on) {
    return `<label class="check-row"><input type="checkbox" name="${esc(name)}" data-input="staff-form"${on ? " checked" : ""}><span>${esc(label)}</span></label>`;
  }

  function submitHtml(iconName, label, tone) {
    return `<button type="submit" class="btn block${tone ? " " + tone : ""}">${icon(iconName, 18)}${esc(label)}</button>`;
  }

  function buttonHtml(action, id, iconName, label, tone) {
    return `<button type="button" class="btn${tone ? " " + tone : ""}" data-action="${esc(action)}" data-id="${Number(id) || 0}">${icon(iconName, 18)}${esc(label)}</button>`;
  }

  /* ---------- one customer ---------- */

  function serviceRow(s) {
    return rowHtml({
      title: s.plan || s.name, dir: s.plan ? "auto" : "ltr", sub: s.detail || (s.plan ? s.name : ""), valueHtml: amountHtml(s.amount, s.unit), valueTone: s.tone,
      action: "staff-service", attrs: { id: Number(s.id) || 0 },
    });
  }

  /** What stops this person now, before anything else on the card. */
  function stateNoteHtml(state) {
    if (state.held) return R.noteHtml(`${state.hold_status || "حساب غیرفعال است"}؛ سرویس‌ها خاموش‌اند و زمانشان حفظ می‌شود.`);
    return state.blocked ? R.noteHtml("این کاربر مسدود است و نمی‌تواند از ربات استفاده کند.", { danger: true }) : "";
  }

  function accessButtonsHtml(card) {
    const { rights, state, id } = card;
    const buttons = [
      state.held ? state.releasable && buttonHtml("staff-enable", id, "power", "فعال کردن", "ghost")
        : rights.disable && buttonHtml("staff-disable", id, "power", "غیرفعال کردن", "is-soft-danger"),
      rights.block && (state.blocked ? buttonHtml("staff-unblock", id, "unlock", "رفع مسدودی", "ghost")
        : buttonHtml("staff-block", id, "ban", "مسدود کردن", "is-soft-danger")),
    ].filter(Boolean);
    return buttons.length ? `<div class="btn-row">${buttons.join("")}</div>` : "";
  }

  function customerHtml(card) {
    const { rights } = card;
    const id = Number(card.id) || 0;
    const tiles = [
      rights.wallet && { label: "کیف پول", tile: "wallet", action: "staff-wallet", attrs: { id } },
      rights.assign && { label: "سرویس", tile: "svc", action: "staff-assign", attrs: { id } },
      rights.points && { label: "امتیاز", tile: "loyalty", action: "staff-points", attrs: { id } },
      rights.message && { label: "پیام", tile: "chat", action: "staff-message", attrs: { id } },
    ];
    const orders = rights.orders && card.paid_count > 0;
    return whoLineHtml(card.name, card.tags, card.joined ? `عضو از ${core.faDigits(card.joined)}` : "") + stateNoteHtml(card.state)
      + rows.shortcutsHtml(tiles, "کارها")
      + listHtml("سرویس‌ها", (card.services || []).map(serviceRow))
      + listHtml("", [
        rowHtml({ title: "کیف پول", valueHtml: moneyHtml(card.wallet), fact: true }),
        rowHtml({ title: "امتیاز", value: num(card.points), fact: true }),
        rowHtml({ title: "خرید موفق", valueHtml: moneyHtml(card.paid_total), fact: true, ...(orders ? { action: "staff-orders-of", attrs: { id } } : {}) }),
        card.username && R.copyFactHtml("یوزرنیم", "@" + card.username),
        card.telegram_id && R.copyFactHtml("آیدی عددی", card.telegram_id),
      ], "مشخصات کاربر")
      + accessButtonsHtml(card);
  }

  /* ---------- windows that change a customer ---------- */

  const PURSES = {
    wallet: { word: "مبلغ", unit: () => core.currency(), text: (n) => moneyHtml(n), balance: "موجودی" },
    points: { word: "امتیاز", unit: () => "امتیاز", text: (n) => `<bdi>${esc(num(n))}</bdi>`, balance: "امتیاز" },
  };

  /** The balance after the typed change, or null while there is nothing to count or it would go below zero. */
  function balanceAfter(balance, draft) {
    const amount = core.parseAmount(draft.amount);
    if (!amount) return null;
    const after = Number(balance) + (draft.mode === "debit" ? -amount : amount);
    return after < 0 ? null : after;
  }

  function afterHtml(kind, balance, draft) {
    const after = balanceAfter(balance, draft);
    const over = after === null && !!core.parseAmount(draft.amount);
    return listHtml("", [over
      ? rowHtml({ title: `${PURSES[kind].balance} بعد از تغییر`, word: "کافی نیست", wordTone: "danger", fact: true })
      : rowHtml({ title: `${PURSES[kind].balance} بعد از تغییر`, valueHtml: after === null ? "—" : PURSES[kind].text(after), valueTone: after === null ? "" : draft.mode === "debit" ? "warn" : "ok", fact: true })], "نتیجه");
  }

  function purseHtml(kind, balance, draft) {
    const p = PURSES[kind];
    const word = draft.mode === "debit" ? "ثبت کاهش" : "ثبت افزایش";
    return listHtml("", [rowHtml({ title: p.balance, valueHtml: p.text(balance), fact: true })], p.balance)
      + `<form data-form="staff-purse"><div class="form-card">${modeTabsHtml(draft.mode)}
        ${fieldHtml({ name: "amount", label: p.word, value: draft.amount, unit: p.unit(), numeric: true })}${reasonFieldHtml(draft.reason)}</div>
        <div id="staff-after">${afterHtml(kind, balance, draft)}</div>${submitHtml("check", word)}</form>`;
  }

  /** A change that shuts someone or something out: what will happen, why, and the one red button. */
  function reasonWindowHtml({ text, label, iconName, draft }) {
    return `<form data-form="staff-reason"><p class="lead">${esc(text)}</p><div class="form-card">${reasonFieldHtml(draft.reason)}</div>${submitHtml(iconName, label, "is-soft-danger")}</form>`;
  }

  function messageHtml(draft) {
    return `<form data-form="staff-message"><label class="form-field"><span>متن پیام</span>
        <textarea name="text" rows="5" maxlength="${MESSAGE_MAX}" data-input="staff-form">${esc(draft.text || "")}</textarea>
        <span class="muted sm">از طرف پشتیبانی در ربات فرستاده می‌شود و در تیکت‌های کاربر می‌ماند. برای درشت کردن: <code dir="ltr">&lt;b&gt;متن&lt;/b&gt;</code></span></label>${submitHtml("send", "فرستادن پیام")}</form>`;
  }

  function newCustomerHtml(draft) {
    return `<form data-form="staff-new-customer"><div class="form-card">
        ${fieldHtml({ name: "telegram_id", label: "آیدی عددی تلگرام", value: draft.telegram_id, numeric: true, max: 13, hint: "عددی که ربات‌هایی مثل userinfobot نشان می‌دهند." })}
        ${fieldHtml({ name: "full_name", label: "نام", value: draft.full_name, max: 128, placeholder: "اختیاری" })}
        ${fieldHtml({ name: "username", label: "یوزرنیم", value: draft.username, max: 64, placeholder: "اختیاری", dir: "ltr" })}</div>${submitHtml("plus", "ساخت کاربر")}</form>`;
  }

  function planSizeText(plan) {
    return [plan.gigabytes ? `${num(plan.gigabytes)} گیگ` : "نامحدود", plan.days ? `${num(plan.days)} روز` : "بدون پایان"].join(" · ");
  }

  function assignHtml(plans) {
    return `<p class="lead">پلن را انتخاب کنید؛ سرویس بدون سفارش و بدون دریافت پول ساخته می‌شود.</p>`
      + listHtml("", plans.map((plan) => rowHtml({
        title: plan.name, dir: "auto", sub: planSizeText(plan), valueHtml: moneyHtml(plan.price), action: "staff-assign-plan", attrs: { id: Number(plan.id) || 0 },
      })), "پلن‌ها");
  }

  /* ---------- one service ---------- */

  function serviceNoteHtml(s) {
    if (s.hold) return R.noteHtml(`${s.hold.label}${s.hold.reason ? `، ${s.hold.reason}` : ""}. زمان باقی‌مانده حفظ می‌شود.`);
    if (!s.error) return "";
    return R.noteHtml(s.error_message || "اطلاعات سرویس نرسید.", { buttonHtml: toolHtml("دوباره", "staff-reopen", { iconName: "refresh" }) });
  }

  function serviceHtml(s) {
    const id = Number(s.id) || 0;
    const rings = R.serviceRingsHtml(s);
    const main = [
      s.rights.renew && buttonHtml("staff-renew", id, "refresh", "تمدید"),
      s.rights.change && buttonHtml("staff-left", id, "plus", "حجم و زمان", "ghost"),
      s.rights.plan && buttonHtml("staff-moves", id, "swap", "تغییر پلن", "ghost"),
    ].filter(Boolean);
    const online = core.formatRelative(s.online_at);
    return `<div class="who"><h3 class="who-name"><bdi dir="auto">${esc(s.plan_name || s.username)}</bdi></h3><p>${R.serviceStateHtml(s)}</p></div>${serviceNoteHtml(s)}
      ${rings ? `<div class="card">${rings}</div>` : ""}${main.length ? `<div class="btn-row">${main.join("")}</div>` : ""}
      ${listHtml("", [
        rowHtml({ title: "مشتری", valueHtml: `<bdi dir="auto">${esc(s.customer.name)}</bdi>`, fact: true, action: "staff-customer", attrs: { id: Number(s.customer.id) || 0 } }),
        s.expire_at && rowHtml({ title: "پایان", value: core.formatMoment(s.expire_at), fact: true }),
        online && rowHtml({ title: "آخرین اتصال", value: online, fact: true }),
        s.username && R.copyFactHtml("یوزرنیم", s.username),
        core.safeUrl(s.subscription_url) && R.copyFactHtml("لینک اشتراک", s.subscription_url),
      ], "مشخصات سرویس")}
      ${s.rights.hold ? `<div class="btn-row">${buttonHtml("staff-service-off", id, "power", "خاموش کردن سرویس", "is-soft-danger")}</div>` : ""}
      ${s.rights.release ? `<div class="btn-row">${buttonHtml("staff-service-on", id, "power", "روشن کردن سرویس", "ghost")}</div>` : ""}`;
  }

  function renewHtml(service, draft) {
    const days = Number(service.plan_days) > 0 ? ` به مدت ${num(service.plan_days)} روز` : "";
    return `<form data-form="staff-renew"><p class="lead">${esc(`دورهٔ تازهٔ «${service.plan_name}»${days} از همین حالا شروع می‌شود و مصرف صفر می‌شود. پولی از کاربر کم نمی‌شود.`)}</p>
      <div class="form-card">${reasonFieldHtml(draft.reason, "برای کاربر هم فرستاده می‌شود.")}</div>${submitHtml("refresh", "تمدید سرویس")}</form>`;
  }

  const PAYMENTS = {
    invoice: ["صورت‌حساب", "با دکمهٔ پرداخت برای مشتری فرستاده می‌شود؛ پلن بعد از پرداخت عوض می‌شود."],
    wallet: ["کیف پول", "همین حالا از کیف پول مشتری کم و پلن عوض می‌شود."],
    free: ["رایگان", "پلن همین حالا عوض می‌شود و پولی گرفته نمی‌شود."],
  };

  /** ``hasPanel``: whether the page that puts an empty list right can be opened from here. */
  function planListHtml(data, serviceId, hasPanel) {
    if ((data.plans || []).length) return R.planPickHtml(data.plans, planSizeText, "staff-move-pick", serviceId);
    const why = data.nothing || {};
    const cta = hasPanel && why.path ? { label: why.label, path: why.path, icon: why.fix === "setting" ? "gear" : "plans" } : null;
    return R.emptyHtml("plans", why.text || "پلن دیگری برای این سرویس نیست.", cta, why.hint);
  }

  function planWaysHtml(plan, serviceId) {
    return R.planWaysHtml(plan, plan.ways, {
      confirm: "staff-move-way", back: "staff-moves", serviceId, payHtml: (way) => (way.amount ? `انتخاب با ${moneyHtml(way.amount)}` : "انتخاب بدون هزینه"),
    });
  }

  /** The last step: how it is paid and why; ``form`` holds the plan, the way and the customer's wallet. */
  function planPayHtml({ plan, way, wallet, draft }) {
    const tabs = way.payments.map((key) => ({ id: key, label: PAYMENTS[key][0] }));
    return `<form data-form="staff-move">${listHtml("", [
      rowHtml({ title: "پلن جدید", valueHtml: `<bdi dir="auto">${esc(plan.name)}</bdi>`, fact: true }),
      rowHtml({ title: way.title, valueHtml: moneyHtml(way.amount), fact: true }),
      rowHtml({ title: "کیف پول مشتری", valueHtml: moneyHtml(wallet), fact: true }),
    ])}<div class="form-card">${modeTabsHtml(draft.mode, tabs, "پرداخت")}<p class="muted sm">${esc(PAYMENTS[draft.mode][1])}</p>
      ${reasonFieldHtml(draft.reason, "برای کاربر هم فرستاده می‌شود.")}</div>${submitHtml("check", draft.mode === "invoice" ? "ارسال صورت‌حساب" : "تغییر پلن")}</form>`;
  }

  function leftHtml(draft) {
    return `<form data-form="staff-left"><div class="form-card">${modeTabsHtml(draft.mode)}
      ${fieldHtml({ name: "days", label: "زمان", value: draft.days, unit: "روز", numeric: true, max: 5 })}
      ${fieldHtml({ name: "gigabytes", label: "حجم", value: draft.gigabytes, unit: "گیگ", numeric: true, max: 8, hint: "هر کدام را که لازم است پر کنید." })}
      ${reasonFieldHtml(draft.reason, "برای کاربر هم فرستاده می‌شود.")}</div>${submitHtml("check", draft.mode === "debit" ? "ثبت کاهش" : "ثبت افزایش")}</form>`;
  }

  root.PGMini.people = Object.freeze({
    customerRowsHtml, customerHtml, purseHtml, afterHtml, balanceAfter, reasonWindowHtml, messageHtml, newCustomerHtml, assignHtml,
    serviceHtml, renewHtml, leftHtml, planListHtml, planWaysHtml, planPayHtml, fieldHtml, reasonFieldHtml, submitHtml, buttonHtml, modeTabsHtml, checkHtml, whoLineHtml, planSizeText,
  });
})(typeof window === "object" ? window : globalThis);
