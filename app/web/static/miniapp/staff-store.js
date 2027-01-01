/* «فروشگاه» of the staff's Mini App (docs/DESIGN_SYSTEM.md, «مینی‌اپ»): its page, the plans, discounts, gift codes, group
   messages and nodes with their windows. Pure functions that return escaped HTML; staff-store-desk.js loads and sends. */
(function (root) {
  "use strict";

  const { core, rows, render: R, people: P } = root.PGMini;
  const { esc, num } = core;
  const { rowHtml, listHtml, moneyHtml } = rows;

  const TEXT_MAX = 4000;
  // Telegram's limit for the text under a photo.
  const CAPTION_MAX = 1024;

  function sentence(...parts) {
    return parts.filter(Boolean).join(" · ");
  }

  /* ---------- the page ---------- */

  /** The words beside «نودها»: only a node in trouble is written. */
  function nodesWords(nodes) {
    if (!nodes) return {};
    if (nodes.down) return { value: `${num(nodes.down)} نود خطا`, valueTone: "danger" };
    return nodes.waiting ? { value: `${num(nodes.waiting)} در حال اتصال`, valueTone: "warn" } : {};
  }

  function pageRow(title, tile, view, extra) {
    return rowHtml({ title, tile, action: "goto", attrs: { view }, ...(extra || {}) });
  }

  function switchesHtml(title, items) {
    return listHtml(title, items.map((s) => rows.switchRowHtml({ id: `switch-${s.code}`, title: s.label, on: s.on, action: "staff-switch", attrs: { code: s.code } })));
  }

  /** The state at a row's end, in the panel's words. */
  function onWord(count) {
    return count ? `${num(count)} روشن` : "خاموش";
  }

  /** The panel's own groups and order of «فروشگاه». */
  function storeHtml({ counts, broadcast }) {
    const has = (key) => Object.prototype.hasOwnProperty.call(counts, key);
    const html = listHtml("چیزی که می‌فروشید", [
      has("plans") && pageRow("پلن‌ها", "plans", "plans", { value: onWord(counts.plans) }),
      has("child_plans") && rowHtml({ title: "پلن زیرمجموعه", tile: "users", action: "staff-child-plans", value: onWord(counts.child_plans) }),
    ]) + listHtml("پیام و تخفیف", [
      broadcast && pageRow("پیام گروهی", "megaphone", "broadcasts"),
      has("discounts") && pageRow("تخفیف‌ها", "discounts", "discounts", { value: onWord(counts.discounts) }),
      has("gifts") && pageRow("کد هدیه", "gift", "gifts", { value: onWord(counts.gifts) }),
    ]);
    return html || R.emptyHtml("lock", "بخشی از فروشگاه برای شما باز نیست.");
  }

  /** What «تنظیمات» changes here. ``nodes``: the panel's nodes once they are read; the page never waits for them. */
  function settingsHtml(store, nodes) {
    return switchesHtml("کلیدهای سریع", store.switches.filter((s) => s.group !== "payment"))
      + switchesHtml("روش‌های پرداخت", store.switches.filter((s) => s.group === "payment"))
      + listHtml("سرور", [store.nodes && pageRow("نودها", "nodes", "nodes", nodesWords(nodes))]);
  }

  /* ---------- plans ---------- */

  function planRow(plan) {
    return rowHtml({
      title: plan.name, dir: "auto", sub: P.planSizeText(plan), value: plan.is_trial ? "رایگان" : core.money(plan.price),
      word: plan.on ? "" : "خاموش", action: "staff-plan", attrs: { id: Number(plan.id) || 0 },
    });
  }

  /** The plans as customers see them: under their categories when the shop has any. */
  function plansHtml(items) {
    const groups = new Map();
    items.forEach((plan) => groups.set(plan.category, [...(groups.get(plan.category) || []), planRow(plan)]));
    if (groups.size < 2 && groups.has("")) return listHtml(`${num(items.length)} پلن`, groups.get(""), "پلن‌ها");
    return Array.from(groups, ([name, list]) => listHtml(name || "بیرون از دسته‌ها", list)).join("");
  }

  function onOffHtml(action, id, on, words) {
    return `<div class="btn-row">${on ? P.buttonHtml(action, id, "power", words.off, "is-soft-danger") : P.buttonHtml(action, id, "power", words.on)}</div>`;
  }

  function planHtml(plan) {
    const facts = listHtml("", [
      rowHtml({ title: "قیمت", valueHtml: moneyHtml(plan.price), fact: true }),
      rowHtml({ title: "مدت", value: plan.days ? `${num(plan.days)} روز` : "بدون پایان", fact: true }),
      rowHtml({ title: "حجم", value: plan.gigabytes ? `${num(plan.gigabytes)} گیگ` : "نامحدود", fact: true }),
      plan.category && rowHtml({ title: "دسته", valueHtml: `<bdi dir="auto">${esc(plan.category)}</bdi>`, fact: true }),
      rowHtml({ title: "ترتیب نمایش", value: num(plan.sort), fact: true }),
    ], "مشخصات پلن");
    const who = `<div class="who"><h3 class="who-name"><bdi dir="auto">${esc(plan.name)}</bdi></h3><p>${rows.stateHtml(plan.on ? "روشن" : "خاموش", plan.on ? "ok" : "")}</p></div>`;
    if (plan.is_trial) return who + facts + `<p class="lead">این پلن تست است و روشن و خاموش کردنش در پنل وب انجام می‌شود.</p>`;
    return who + facts + `<div class="btn-row">${P.buttonHtml("staff-plan-edit", plan.id, "pencil", "ویرایش", "ghost")}${P.buttonHtml("staff-plan-copy", plan.id, "copy", "کپی", "ghost")}</div>`
      + onOffHtml("staff-plan-switch", plan.id, plan.on, { on: "روشن کردن پلن", off: "خاموش کردن پلن" });
  }

  function planFormHtml(draft) {
    return `<form data-form="staff-plan"><div class="form-card">
      ${P.fieldHtml({ name: "name", label: "نام", value: draft.name, max: 128 })}
      ${P.fieldHtml({ name: "price", label: "قیمت", value: draft.price, unit: core.currency(), numeric: true, max: 15 })}
      ${P.fieldHtml({ name: "days", label: "مدت", value: draft.days, unit: "روز", numeric: true, max: 6, hint: "صفر یعنی بدون پایان." })}
      ${P.fieldHtml({ name: "gb", label: "حجم", value: draft.gb, unit: "گیگ", numeric: true, max: 10, hint: "صفر یعنی نامحدود." })}
      ${P.fieldHtml({ name: "sort", label: "ترتیب نمایش", value: draft.sort, numeric: true, max: 7, hint: "عدد کوچک‌تر بالاتر دیده می‌شود." })}</div>
      ${P.submitHtml("check", "ذخیره")}</form>`;
  }

  /* ---------- gift codes ---------- */

  function codeValueHtml(code) {
    return code.kind === "wallet" ? moneyHtml(code.amount) : `<bdi>${num(code.percent)}٪</bdi> تخفیف`;
  }

  function usedText(code) {
    return code.max_uses ? `${num(code.used)} از ${num(code.max_uses)} بار` : `${num(code.used)} بار مصرف`;
  }

  const stateTone = (state) => (state === "منقضی" || state === "تمام‌شده" ? "warn" : "");

  function codesHtml(items) {
    return listHtml(`${num(items.length)} کد`, items.map((c) => rowHtml({
      title: c.code, dir: "ltr", sub: sentence(c.kind === "wallet" ? "شارژ کیف پول" : "تخفیف خرید", usedText(c)), valueHtml: c.kind === "wallet" ? esc(core.money(c.amount)) : codeValueHtml(c),
      word: c.state, wordTone: stateTone(c.state), action: "staff-code", attrs: { id: Number(c.id) || 0 },
    })), "کدها");
  }

  function codeHtml(code) {
    return listHtml("", [
      R.copyFactHtml("کد", code.code),
      rowHtml({ title: "نوع", value: code.kind === "wallet" ? "شارژ کیف پول" : "تخفیف خرید", fact: true }),
      rowHtml({ title: code.kind === "wallet" ? "مبلغ" : "درصد", valueHtml: codeValueHtml(code), fact: true }),
      code.cap && rowHtml({ title: "سقف تخفیف", valueHtml: moneyHtml(code.cap), fact: true }),
      rowHtml({ title: "استفاده", value: usedText(code), fact: true }),
      code.per_user && rowHtml({ title: "برای هر نفر", value: `${num(code.per_user)} بار`, fact: true }),
      rowHtml({ title: "پایان", value: code.ends_at ? core.formatMoment(code.ends_at) : "ندارد", fact: true }),
      code.limited && rowHtml({ title: "شرط خرید", value: "دارد", fact: true }),
      code.note && rowHtml({ title: "یادداشت", valueHtml: `<bdi dir="auto">${esc(code.note)}</bdi>`, fact: true }),
      code.state && rowHtml({ title: "وضعیت", word: code.state, wordTone: stateTone(code.state), fact: true }),
    ], "مشخصات کد") + onOffHtml("staff-code-switch", code.id, code.on, { on: "روشن کردن کد", off: "خاموش کردن کد" });
  }

  const CODE_KINDS = [{ id: "wallet", label: "شارژ کیف پول" }, { id: "discount", label: "تخفیف خرید" }];
  const OPTIONAL = "اختیاری";

  function codeFormHtml(draft) {
    const isMoney = draft.mode === "wallet";
    return `<form data-form="staff-code"><div class="form-card">${P.modeTabsHtml(draft.mode, CODE_KINDS, "نوع کد")}
      ${P.fieldHtml(isMoney ? { name: "money", label: "مبلغ", value: draft.money, unit: core.currency(), numeric: true, max: 15 }
        : { name: "percent", label: "درصد تخفیف", value: draft.percent, unit: "درصد", numeric: true, max: 3 })}
      ${P.fieldHtml({ name: "code", label: "کد", value: draft.code, max: 64, dir: "ltr", placeholder: OPTIONAL, hint: "خالی بماند، خودش ساخته می‌شود." })}
      ${P.fieldHtml({ name: "max_uses", label: "سقف کل استفاده", value: draft.max_uses, unit: "بار", numeric: true, max: 5, hint: "خالی یعنی بدون سقف." })}
      ${P.fieldHtml({ name: "per_user", label: "سقف هر نفر", value: draft.per_user, unit: "بار", numeric: true, max: 5, hint: "خالی یعنی بدون سقف." })}
      ${P.fieldHtml({ name: "days", label: "مدت اعتبار", value: draft.days, unit: "روز", numeric: true, max: 5, hint: "خالی یعنی بدون پایان." })}
      ${P.fieldHtml({ name: "note", label: "یادداشت", value: draft.note, max: 200, placeholder: OPTIONAL })}</div>
      ${P.submitHtml("plus", "ساخت کد")}</form>`;
  }

  /* ---------- discounts ---------- */

  function reductionHtml(d) {
    return d.kind === "percent" ? `<bdi>${num(d.value)}٪</bdi>` : moneyHtml(d.value);
  }

  function endText(d) {
    return d.ends_at ? core.formatDateTime(d.ends_at) : "";
  }

  function discountsHtml(items) {
    return listHtml(`${num(items.length)} تغییر قیمت`, items.map((d) => rowHtml({
      title: d.title, dir: "auto", sub: sentence(d.scope, d.ends_at ? `تا ${endText(d)}` : "دائمی"), valueHtml: d.kind === "percent" ? reductionHtml(d) : esc(core.money(d.value)), word: d.on ? "" : "خاموش",
      action: "staff-discount", attrs: { id: Number(d.id) || 0 },
    })), "تخفیف‌ها");
  }

  function discountHtml(d) {
    return listHtml("", [
      rowHtml({ title: "کاهش قیمت", valueHtml: reductionHtml(d), fact: true }),
      rowHtml({ title: "برای", valueHtml: `<bdi dir="auto">${esc(d.scope)}</bdi>`, fact: true }),
      rowHtml({ title: "شروع", value: core.formatMoment(d.created_at), fact: true }),
      rowHtml({ title: "پایان", value: d.ends_at ? core.formatMoment(d.ends_at) : "تا وقتی متوقف شود", fact: true }),
      rowHtml({ title: "خبر به مشتری‌ها", value: d.announced ? "فرستاده شده" : "ندارد", fact: true }),
      d.state && rowHtml({ title: "وضعیت", word: d.state, fact: true }),
    ], "مشخصات تخفیف") + (d.on ? `<div class="btn-row">${P.buttonHtml("staff-discount-stop", d.id, "cancel", "توقف تخفیف", "is-soft-danger")}</div>` : "");
  }

  const REDUCTIONS = [{ id: "percent", label: "درصدی" }, { id: "amount", label: "مبلغی" }];

  /** A choice of the form as a row; its window comes back here with the answer. */
  function pickRowHtml(title, value, action) {
    return listHtml("", [rowHtml({ title, valueHtml: `<bdi dir="auto">${esc(value)}</bdi>`, fact: true, action })], title);
  }

  function discountFormHtml(draft, targetLabel) {
    const isPercent = draft.mode === "percent";
    return `<form data-form="staff-discount">${pickRowHtml("برای", targetLabel, "staff-discount-target")}<div class="form-card">
      ${P.fieldHtml({ name: "title", label: "عنوان", value: draft.title, max: 128, hint: "در پیام مشتری‌ها هم دیده می‌شود." })}
      ${P.modeTabsHtml(draft.mode, REDUCTIONS, "نوع تخفیف")}
      ${P.fieldHtml(isPercent ? { name: "percent", label: "درصد تخفیف", value: draft.percent, unit: "درصد", numeric: true, max: 3 }
        : { name: "money", label: "مبلغ تخفیف", value: draft.money, unit: core.currency(), numeric: true, max: 15 })}
      ${P.fieldHtml({ name: "hours", label: "مدت", value: draft.hours, unit: "ساعت", numeric: true, max: 5, hint: "خالی یعنی تا وقتی خودتان متوقفش کنید." })}
      ${P.checkHtml("notify", "به مشتری‌ها هم خبر داده شود", draft.notify)}</div>
      ${P.submitHtml("check", "شروع تخفیف")}</form>`;
  }

  /** Everything a discount can be for, as one list of answers: «all», «fixed», «plan:3», «category:2». */
  function discountTargets(page) {
    const of = (kind, items) => (items || []).map((item) => ({ id: `${kind}:${item.id}`, label: item.label }));
    return {
      wide: page.scopes.filter((s) => s.id === "all" || s.id === "fixed"), plans: of("plan", page.plans), categories: of("category", page.categories),
    };
  }

  function targetLabel(page, id) {
    const { wide, plans, categories } = discountTargets(page);
    const found = [...wide, ...plans, ...categories].find((t) => t.id === id);
    return found ? found.label : "";
  }

  function targetsHtml(page, current) {
    const { wide, plans, categories } = discountTargets(page);
    const pick = "staff-discount-target-pick";
    return rows.choicesHtml("", wide, current, pick) + rows.choicesHtml("دسته‌ها", categories, current, pick) + rows.choicesHtml("پلن‌ها", plans, current, pick);
  }

  /* ---------- group messages ---------- */

  /** What is unusual about a message: it waits, it stopped, or some never got it. */
  function broadcastState(b) {
    if (b.active && b.send_after && Date.parse(b.send_after) > Date.now()) return { word: "زمان‌بندی‌شده", wordTone: "warn" };
    if (b.tone) return { word: b.status, wordTone: b.tone };
    return b.failed > 0 ? { word: `${num(b.failed)} ناموفق`, wordTone: "danger" } : {};
  }

  function broadcastsHtml(items) {
    return listHtml(`${num(items.length)} پیام`, items.map((b) => rowHtml({
      title: b.text || "بدون متن", dir: "auto", sub: sentence(b.audience, core.formatDateTime(b.created_at)),
      valueHtml: `<bdi dir="ltr">${num(b.sent)}/${num(b.total)}</bdi>`, ...broadcastState(b),
      action: "staff-broadcast", attrs: { id: Number(b.id) || 0 },
    })));
  }

  function broadcastHtml(b) {
    return `<p class="receipt-text" dir="auto">${esc(b.text || "بدون متن")}</p>` + listHtml("", [
      rowHtml({ title: "گیرنده‌ها", valueHtml: `<bdi dir="auto">${esc(b.audience)}</bdi>`, fact: true }),
      rowHtml({ title: "فرستاده شد", value: `${num(b.sent)} از ${num(b.total)} نفر`, fact: true }),
      b.failed > 0 && rowHtml({ title: "نرسید", value: `${num(b.failed)} نفر`, valueTone: "danger", fact: true }),
      rowHtml({ title: "زمان", value: core.formatMoment(b.send_after || b.created_at), fact: true }),
      rowHtml({ title: "وضعیت", word: b.status, wordTone: b.tone || "ok", fact: true }),
    ], "مشخصات پیام") + broadcastActionHtml(b);
  }

  /** While it goes out it can be stopped; for 48 hours after that it can be taken back. */
  function broadcastActionHtml(b) {
    const button = b.active ? P.buttonHtml("staff-broadcast-stop", b.id, "cancel", "توقف ارسال", "is-soft-danger")
      : b.reachable > 0 && P.buttonHtml("staff-broadcast-take-back", b.id, "trash", "پاک کردن از چت‌ها", "is-soft-danger");
    return button ? `<div class="btn-row">${button}</div>` : "";
  }

  function audienceHtml(count) {
    return listHtml("", [rowHtml({ title: "تعداد گیرنده", value: count == null ? "…" : `${num(count)} نفر`, fact: true })], "تعداد گیرنده");
  }

  /** The photo of the message: the field to choose it, or its name and the way to drop it. */
  function photoHtml(photo) {
    if (photo) return listHtml("", [rowHtml({ title: "عکس", valueHtml: `<bdi dir="auto">${esc(photo.name)}</bdi>`, fact: true })], "عکس")
      + `<div class="btn-row">${P.buttonHtml("staff-photo-drop", 0, "trash", "حذف عکس", "is-soft-danger")}</div>`;
    return `<label class="file-field"><span class="file-field-label">افزودن عکس</span><span class="muted sm">اختیاری؛ JPG، PNG یا WebP تا ۱۰ مگابایت</span>
        <input type="file" name="photo" class="visually-hidden" accept="image/jpeg,image/png,image/webp" data-input="staff-photo"></label>`;
  }

  function buttonsHtml(page, chosen) {
    return `<p class="lead">تا ${num(page.buttons_max)} دکمه زیر پیام می‌آید.</p>${rows.choicesHtml("", page.buttons, chosen, "staff-msg-button")}`
      + `<button type="button" class="btn block" data-action="staff-msg-buttons-done">تأیید</button>`;
  }

  function broadcastFormHtml(draft, segment, count) {
    const limit = draft.photo ? CAPTION_MAX : TEXT_MAX;
    return `<form data-form="staff-broadcast">${pickRowHtml("گیرنده‌ها", segment.label, "staff-segment")}
      <p class="lead">${esc(segment.days ? `${segment.hint} (${num(segment.days)} روز).` : `${segment.hint}.`)}</p>
      <label class="form-field"><span>متن پیام</span><textarea name="text" rows="6" maxlength="${limit}" data-input="staff-form">${esc(draft.text || "")}</textarea><span class="muted sm">برای درشت کردن: <code dir="ltr">&lt;b&gt;متن&lt;/b&gt;</code></span></label>
      ${photoHtml(draft.photo)}${pickRowHtml("دکمه‌های زیر پیام", draft.buttons.length ? `${num(draft.buttons.length)} دکمه` : "بدون دکمه", "staff-msg-buttons")}
      <div id="staff-after">${audienceHtml(count)}</div>${P.submitHtml("send", "فرستادن پیام")}</form>`;
  }

  function segmentsHtml(segments, current) {
    const groups = new Map();
    segments.forEach((s) => groups.set(s.group, [...(groups.get(s.group) || []), s]));
    return Array.from(groups, ([name, list]) => rows.choicesHtml(name, list, current, "staff-segment-pick")).join("");
  }

  /* ---------- nodes ---------- */

  function nodesHtml(page) {
    return listHtml(`${num(page.items.length)} نود`, page.items.map((n) => rowHtml({
      title: n.name, dir: "auto", subHtml: n.address ? `<bdi dir="ltr">${esc(n.address)}</bdi>` : "", word: n.kind === "ok" ? "" : n.state, wordTone: n.tone, action: "staff-node", attrs: { id: Number(n.id) || 0 },
    })), "نودها");
  }

  function nodeHtml(node) {
    return listHtml("", [
      rowHtml({ title: "وضعیت", word: node.state, wordTone: node.tone || (node.kind === "ok" ? "ok" : ""), fact: true }),
      node.address && R.copyFactHtml("آدرس", node.address),
      node.core && rowHtml({ title: "نسخهٔ هسته", valueHtml: `<bdi dir="ltr">${esc(node.core)}</bdi>`, fact: true }),
    ], "مشخصات نود") + (node.kind === "disabled" ? "" : `<div class="btn-row">${P.buttonHtml("staff-node-reconnect", node.id, "refresh", "اتصال دوباره", "ghost")}</div>`);
  }

  root.PGMini.store = Object.freeze({
    storeHtml, settingsHtml, plansHtml, planHtml, planFormHtml, codesHtml, codeHtml, codeFormHtml, discountsHtml, discountHtml, discountFormHtml, targetLabel, targetsHtml,
    broadcastsHtml, broadcastHtml, broadcastFormHtml, buttonsHtml, audienceHtml, segmentsHtml, nodesHtml, nodeHtml,
  });
})(typeof window === "object" ? window : globalThis);
