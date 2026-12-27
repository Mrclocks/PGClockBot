/* The Mini App's finance for staff (docs/DESIGN_SYSTEM.md, «مینی‌اپ»): receipts that wait, orders, payments and the sales
   report. Pure functions that return escaped HTML; staff-desk.js loads the data and sends the forms. */
(function (root) {
  "use strict";

  const { core, rows, render: R, people } = root.PGMini;
  const { esc, num } = core;
  const { icon, rowHtml, listHtml, moneyHtml, tagsHtml, badge } = rows;

  function sentence(...parts) {
    return parts.filter(Boolean).join(" · ");
  }

  /** One order or payment in a list; its state is written only when it is not the usual one. */
  function moneyRow(item, action) {
    return rowHtml({
      title: item.name, dir: "auto", tagsHtml: tagsHtml(item.tags), sub: sentence(core.formatDateTime(item.created_at), item.subject),
      valueHtml: moneyHtml(item.amount), word: item.tone ? item.status : "", wordTone: item.tone, action, attrs: { id: Number(item.id) || 0 },
    });
  }

  function orderRowsHtml(items) {
    return listHtml("", items.map((item) => moneyRow(item, "staff-order")), "سفارش‌ها");
  }

  function paymentRowsHtml(items) {
    return listHtml("", items.map((item) => moneyRow(item, "staff-payment")), "پرداخت‌ها");
  }

  function receiptRowsHtml(items) {
    return listHtml("", items.map((r) => rowHtml({
      title: r.payer || "مشتری", dir: "auto", tagsHtml: tagsHtml(r.tags), sub: sentence(core.formatDateTime(r.created_at), r.kind === "topup" ? R.reviewKindText(r) : r.plan_name || "خرید سرویس"),
      valueHtml: moneyHtml(r.amount), word: r.same_amount ? "هم‌مبلغ" : "", wordTone: "warn", action: "open-review", attrs: { id: Number(r.id) || 0 },
    })), "رسیدهای در انتظار");
  }

  function factsHtml(item, canPeople, extra) {
    return listHtml("", [
      rowHtml({ title: "مشتری", valueHtml: `<bdi dir="auto">${esc(item.name)}</bdi>`, fact: true, ...(canPeople && item.customer_id ? { action: "staff-customer", attrs: { id: Number(item.customer_id) || 0 } } : {}) }),
      item.subject && rowHtml({ title: "بابت", valueHtml: `<bdi dir="auto">${esc(item.subject)}</bdi>`, fact: true }),
      rowHtml({ title: "مبلغ", valueHtml: moneyHtml(item.amount), fact: true }),
      rowHtml({ title: "وضعیت", word: item.status, wordTone: item.tone, fact: true }),
      rowHtml({ title: "روش پرداخت", value: item.method, fact: true }),
      rowHtml({ title: "زمان", value: core.formatMoment(item.created_at), fact: true }),
      ...(extra || []),
    ], "مشخصات");
  }

  function orderHtml(item, canPeople) {
    return factsHtml(item, canPeople, [
      item.service_id && canPeople && rowHtml({ title: "سرویس", value: "دیدن", fact: true, action: "staff-service", attrs: { id: Number(item.service_id) || 0 } }),
    ]);
  }

  function paymentHtml(item, canPeople) {
    return factsHtml(item, canPeople, [item.note && rowHtml({ title: "توضیح", valueHtml: `<bdi dir="auto">${esc(item.note)}</bdi>`, fact: true })])
      + (item.can_void ? R.dangerButtonHtml(item.open_void ? "staff-void-resume" : "staff-void", item.id, "cancel", item.open_void ? "ادامهٔ ابطال" : "ابطال پرداخت") : "");
  }

  function voidHtml(item, draft) {
    const text = item.is_topup
      ? "مبلغ از کیف پول مشتری کم می‌شود. اگر خرج شده باشد، انجام نمی‌شود."
      : "سرویس این پرداخت غیرفعال می‌شود و برگشت ندارد.";
    return `<form data-form="staff-void"><p class="lead">${esc(text)}</p><div class="form-card">${people.reasonFieldHtml(draft.reason)}
        ${item.is_topup ? "" : people.checkHtml("refund", "برگشت مبلغ به کیف پول", draft.refund)}${people.checkHtml("fake", "رسید جعلی بود (امتیاز اعتماد کم می‌شود)", draft.fake)}</div>
      ${people.submitHtml("cancel", "ابطال پرداخت", "is-soft-danger")}</form>`;
  }

  /* ---------- the report ---------- */

  const PERIODS = [
    { id: "day", label: "امروز", before: "دیروز" },
    { id: "week", label: "این هفته", before: "هفتهٔ قبل" },
    { id: "month", label: "این ماه", before: "ماه قبل" },
  ];

  function periodOf(id) {
    return PERIODS.find((p) => p.id === id) || PERIODS[1];
  }

  function changeHtml(pct, before) {
    if (pct == null || !Number.isFinite(Number(pct))) return "";
    if (Number(pct) === 0) return badge(`برابر با ${before}`);
    return badge(`${pct > 0 ? "▲" : "▼"} ${num(Math.abs(pct))}٪ نسبت به ${before}`, pct > 0 ? "ok" : "warn");
  }

  // The same drawings as in the panel's report; any other method is an online one.
  const METHOD_ICONS = Object.freeze({ card: "card", wallet: "wallet", stars: "spark", staff_free: "gift", "—": "help" });

  function methodsHtml(methods, period) {
    const count = methods.reduce((sum, m) => sum + (Number(m.count) || 0), 0);
    return rows.shareHtml("روش پرداخت", period, rows.figureHtml(num(count), "پرداخت"), methods.map((m) => ({
      icon: METHOD_ICONS[m.method] || "globe", title: m.label, sub: `${num(m.count)} پرداخت · ${num(m.share_pct)}٪`, valueHtml: moneyHtml(m.amount), weight: m.amount,
    })));
  }

  function reportHtml(r) {
    const period = periodOf(r.period);
    const change = changeHtml(r.change_pct, period.before);
    return `<section class="card sales-card" aria-label="فروش ${esc(period.label)}">
        <span class="sales-head"><span class="card-title">فروش ${esc(period.label)}</span>${rows.toolHtml(period.label, "staff-period", { iconName: "sort" })}</span>
        <strong class="hero">${moneyHtml(r.total)}</strong>${change ? `<span class="muted sm">${change}</span>` : ""}
        ${rows.weekChartHtml(r.days, `فروش ${num((r.days || []).length)} روز گذشته`)}</section>`
      + rows.figuresHtml([
        { label: "سفارش", value: num(r.orders), sub: `${period.before}: ${num(r.previous_orders)}` },
        { label: "تمدید", value: num(r.renewals), sub: `${period.before}: ${num(r.previous_renewals)}` },
      ], "تعداد")
      + methodsHtml(r.methods || [], period.label);
  }

  function moreHtml(action, name, label, isBusy) {
    return `<button type="button" class="btn ghost block" data-action="${esc(action)}" data-list="${esc(name)}"${isBusy ? " disabled" : ""}>${icon("more", 18)}${esc(isBusy ? "در حال دریافت…" : label)}</button>`;
  }

  root.PGMini.money = Object.freeze({
    receiptRowsHtml, orderRowsHtml, paymentRowsHtml, orderHtml, paymentHtml, voidHtml, reportHtml, moreHtml, PERIODS, periodOf,
  });
})(typeof window === "object" ? window : globalThis);
