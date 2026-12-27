/* The representatives and the choice of the home's shortcuts in the staff's Mini App (docs/DESIGN_SYSTEM.md, «مینی‌اپ»).
   Pure functions that return escaped HTML; staff-desk.js and staff-store-desk.js load the data and send the choice. */
(function (root) {
  "use strict";

  const { core, rows, render: R, people: P } = root.PGMini;
  const { esc, num } = core;
  const { icon, rowHtml, listHtml, moneyHtml, tagsHtml } = rows;

  /* ---------- representatives ---------- */

  /** The list shows the number it is sorted by; by name or age there is none. */
  function resellerNumber(r) {
    if (r.customers != null) return { value: `${num(r.customers)} مشتری` };
    return r.sales != null ? { valueHtml: moneyHtml(r.sales) } : {};
  }

  function resellerRowsHtml(items) {
    return listHtml("", items.map((r) => rowHtml({
      title: r.name, dir: "auto", tagsHtml: tagsHtml(r.tags), sub: r.plan, ...resellerNumber(r), word: r.state, wordTone: "danger",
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

  function childRowsHtml(items) {
    return listHtml("", items.map((c) => rowHtml({
      title: c.name || c.username, dir: "auto", sub: c.name ? c.username : "", value: c.gigabytes ? `${num(c.sold)} از ${num(c.gigabytes)} گیگ` : "",
      word: c.state, wordTone: c.tone, action: "staff-child", attrs: { id: Number(c.id) || 0 },
    })), "زیرنمایندگان");
  }

  function childHtml(c, hasPanel) {
    return P.whoLineHtml(c.name || c.username, [], "") + (c.refusal ? R.noteHtml(c.refusal) : "") + listHtml("", [
      c.username && R.copyFactHtml("ادمین پاسارگارد", c.username),
      ...(c.is_payg ? [rowHtml({ title: "نوع حساب", value: "به‌اندازهٔ مصرف", fact: true })] : shareRows(c)),
      rowHtml({ title: "فروخته‌شده", value: `${num(c.sold)} گیگ`, fact: true }),
      c.ends_at && rowHtml({ title: "پایان زمان", value: core.formatMoment(c.ends_at), fact: true }),
      rowHtml({ title: "وضعیت", word: c.state || "فعال", wordTone: c.state ? c.tone : "ok", fact: true }),
    ], "مشخصات زیرنماینده") + (hasPanel ? listHtml("در پنل وب", [rowHtml({ title: "تغییر سهم و دسترسی", tile: "external", action: "open-panel", attrs: { path: "/resellers" }, goIcon: "external" })]) : "");
  }

  /* ---------- the shortcuts of the home ---------- */

  function shortcutRow(item, on) {
    return `<button type="button" class="list-row choice-row" data-action="staff-shortcut-pick" data-id="${esc(item.id)}" aria-pressed="${on}"><span class="row-text"><span class="row-title">${esc(item.label)}</span></span>${icon(on ? "check" : "plus", 18)}</button>`;
  }

  /** ``keys``: what is chosen now, in its order on the home. */
  function shortcutsFormHtml(items, keys, limit) {
    const chosen = keys.map((key) => items.find((item) => item.id === key)).filter(Boolean);
    return `<form data-form="staff-shortcuts"><p class="lead">${esc(`تا ${num(limit)} میان‌بر. به همان ترتیبی که انتخاب می‌کنید در خانه می‌آیند.`)}</p>
      ${listHtml("در خانه", chosen.map((item) => shortcutRow(item, true)))}${listHtml("بقیه", items.filter((item) => !keys.includes(item.id)).map((item) => shortcutRow(item, false)))}
      ${P.submitHtml("check", "ذخیره")}</form>`;
  }

  root.PGMini.office = Object.freeze({ resellerRowsHtml, resellerHtml, childRowsHtml, childHtml, shortcutsFormHtml });
})(typeof window === "object" ? window : globalThis);
