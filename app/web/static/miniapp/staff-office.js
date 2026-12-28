/* The representatives in the staff's Mini App (docs/DESIGN_SYSTEM.md, «مینی‌اپ»). Pure functions that return escaped
   HTML; staff-desk.js loads the data. */
(function (root) {
  "use strict";

  const { core, rows, render: R, people: P } = root.PGMini;
  const { esc, num } = core;
  const { rowHtml, listHtml, moneyHtml, tagsHtml } = rows;

  /* ---------- representatives ---------- */

  /** The list shows the number it is sorted by; by name or age there is none. */
  function resellerNumber(r) {
    if (r.customers != null) return { value: `${num(r.customers)} مشتری` };
    return r.sales != null ? { valueHtml: moneyHtml(r.sales) } : {};
  }

  function resellerRowsHtml(items) {
    return listHtml("", items.map((r) => rowHtml({
      title: r.name, dir: "auto", tagsHtml: tagsHtml(r.tags), sub: r.sub, ...resellerNumber(r),
      action: "staff-reseller", attrs: { id: Number(r.id) || 0 },
    })), "نمایندگان");
  }

  /** Volume and users of a package; zero is without a limit. */
  function shareRows(item) {
    return [
      rowHtml({ title: "حجم", value: item.gigabytes ? `${num(item.gigabytes)} گیگ` : "نامحدود", fact: true }),
      rowHtml({ title: "سقف کاربر", value: item.users ? `${num(item.users)} نفر` : "نامحدود", fact: true }),
    ];
  }

  function resellerHtml(r) {
    const note = r.state ? R.noteHtml(r.state === "مسدود" ? "فروش این نماینده به‌خاطر حساب مصرفی بسته است." : "نمایندگی این شخص غیرفعال است.", { danger: true }) : "";
    return P.whoLineHtml(r.name, r.tags, "") + note
      + rows.figuresHtml([
        { label: "مشتری", value: num(r.customers), sub: "نفر" }, { label: "فروش ۳۰ روز", value: num(r.sales), sub: core.currency() },
      ], "خلاصهٔ نماینده")
      + listHtml("", [
        rowHtml({ title: "کیف پول", valueHtml: moneyHtml(r.wallet), fact: true }),
        r.plan && rowHtml({ title: "پلن", valueHtml: `<bdi dir="auto">${esc(r.plan)}</bdi>`, fact: true }),
        rowHtml({ title: "نوع حساب", value: r.is_payg ? "به‌اندازهٔ مصرف" : r.has_package ? "پلن ثابت" : "بدون پلن", fact: true }),
        ...(r.is_payg || !r.has_package ? [] : shareRows(r)),
        r.ends_at && rowHtml({ title: "پایان", value: core.formatMoment(r.ends_at), fact: true }),
        r.pg_username && R.copyFactHtml("ادمین پاسارگارد", r.pg_username),
        r.bot && R.copyFactHtml("ربات", "@" + r.bot),
        r.is_payg && rowHtml({ title: "گزارش مصرف", tile: "chart", action: "staff-reseller-usage", attrs: { id: Number(r.id) || 0 } }),
      ], "مشخصات نماینده")
      + `<div class="btn-row">${P.buttonHtml("staff-customer", r.id, "account", "کیف پول، پیام و دسترسی", "ghost")}</div>`;
  }

  root.PGMini.office = Object.freeze({ resellerRowsHtml, resellerHtml });
})(typeof window === "object" ? window : globalThis);
