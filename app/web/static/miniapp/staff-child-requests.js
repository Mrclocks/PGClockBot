/* What customers asked a representative for in its bot (approve, reject), and its settings for selling that, in the Mini App.
   The markup is pure functions that return escaped HTML; windows and sending are the desk's (staff-desk.js, ``kit``). */
(function (root) {
  "use strict";

  const { core, render: R, rows, people: P, children: C } = root.PGMini;
  const { esc, num } = core;
  const { rowHtml, listHtml } = rows;

  const PATH = "child-requests";
  const SALES_PATH = "child-sales";
  const priceText = (price) => (price ? core.money(price) : "رایگان");

  /* ---------- markup ---------- */

  function rowOf(item) {
    return rowHtml({
      title: item.name, dir: "auto", sub: `${item.renewal ? "تمدید" : "درخواست"} · ${item.plan}`, value: priceText(item.price),
      word: item.state, wordTone: item.can_approve ? "warn" : "", action: "staff-child-request", attrs: { id: Number(item.id) || 0 },
    });
  }

  function listWindowHtml(page) {
    const settings = listHtml("", [rowHtml({ title: "تنظیمات زیرمجموعه", tile: "gear", action: "staff-child-sales" })], "تنظیمات");
    if (!page.items.length) return R.emptyHtml("receipt", "درخواستی نیست.") + settings;
    const turn = (to, icon, label) => P.buttonHtml("staff-child-requests-page", to, icon, label, "ghost");
    const pager = [page.page > 1 && turn(page.page - 1, "back", "قبلی"), page.page < page.pages && turn(page.page + 1, "chevron", "بعدی")].filter(Boolean);
    return listHtml(`${num(page.total)} درخواست`, page.items.map(rowOf), "درخواست‌ها") + (pager.length ? `<div class="btn-row">${pager.join("")}</div>` : "") + settings;
  }

  function cardHtml(item) {
    const fact = (title, value) => rowHtml({ title, value, fact: true });
    const facts = listHtml("", [
      rowHtml({ title: "پلن", valueHtml: `<bdi dir="auto">${esc(item.plan)}</bdi>`, fact: true }),
      fact("مبلغ", priceText(item.price)),
      fact("حجم", `${num(item.gigabytes)} گیگ`),
      fact("سقف کاربر", item.users ? `${num(item.users)} کاربر` : "نامحدود"),
      fact("مدت", item.days ? `${num(item.days)} روز` : "با پلن شما"),
      item.username && rowHtml({ title: "نام کاربری", valueHtml: `<bdi dir="ltr">${esc(item.username)}</bdi>`, fact: true }),
      item.created_at && fact("تاریخ", core.formatDate(item.created_at)),
      item.cost > 0 && fact("هزینه برای شما", core.money(item.cost)),
    ], "مشخصات درخواست");
    const buttons = [
      item.can_approve && P.buttonHtml("staff-child-request-approve", item.id, "check", "تأیید"),
      item.can_reject && P.buttonHtml("staff-child-request-reject", item.id, "close", "رد", "is-soft-danger"),
    ].filter(Boolean);
    return P.whoLineHtml(item.name, [], item.state) + (item.problem ? R.noteHtml(item.problem) : "") + facts
      + (buttons.length ? `<div class="btn-row">${buttons.join("")}</div>` : "");
  }

  function salesHtml(page, draft) {
    return `<form data-form="staff-child-sales">${page.note ? R.noteHtml(page.note) : ""}
      <div class="form-card">${P.checkHtml("on", "فروش پلن زیرمجموعه در ربات", draft.on)}${P.checkHtml("auto", "تأیید خودکار بعد از پرداخت قطعی", draft.auto)}</div>
      ${rows.choicesHtml("یادآوری پایان", page.warn_choices, draft.warn, "staff-child-sales-warn")}
      <div class="form-card">${P.checkHtml("terms_on", "نمایش قوانین پیش از درخواست", draft.terms_on)}<label class="form-field"><span>متن قوانین</span><textarea name="terms" rows="5" maxlength="${Number(page.terms_max) || 3000}" data-input="staff-form">${esc(draft.terms)}</textarea>
      <span class="muted sm">تا متنی ننویسید چیزی پرسیده نمی‌شود.</span></label>
      <label class="form-field"><span>متن دکمه موافقت</span><input name="terms_button" maxlength="${Number(page.button_max) || 64}" value="${esc(draft.terms_button)}" data-input="staff-form"></label>
      ${P.checkHtml("terms_again", "پذیرش دوباره بعد از تغییر متن", draft.terms_again)}</div>${P.submitHtml("check", "ذخیره")}</form>`;
  }

  function approveQuestion(item) {
    if (item.cost) return `${core.money(item.cost)} از کیف پول شما کم می‌شود و برنمی‌گردد. تأیید شود؟`;
    return item.renewal ? "این تمدید انجام شود؟" : "زیرمجموعه ساخته و اطلاعات ورودش برای خریدار فرستاده شود؟";
  }

  function rejectQuestion(item) {
    const isPaid = item.can_approve && item.price;
    return isPaid ? `رد شود؟ ${core.money(item.price)} به کیف پول خریدار برمی‌گردد.` : "رد شود؟ خریدار می‌تواند دوباره درخواست بدهد.";
  }

  /* ---------- windows ---------- */

  /** ``kit``: as for ``createChildrenDesk``. */
  function createChildRequestsDesk(kit) {
    const { host, send, openForm, openWindow, changed } = kit;
    const items = new Map();
    let shownPage = 1;

    function openList(page = shownPage) {
      shownPage = page;
      return C.readWindow(kit, { kind: "staff-child-requests", title: "درخواست‌های زیرمجموعگی", path: `${PATH}?page=${page}`, window: { reopen: () => openList(page) } }, (answer, seq) => {
        items.clear();
        answer.items.forEach((item) => items.set(item.id, item));
        host.setSheetBody(seq, listWindowHtml(answer));
      });
    }

    function openCard(id) {
      const item = items.get(id);
      if (item) openWindow("staff-child-request", item.renewal ? "درخواست تمدید" : "درخواست زیرمجموعگی", cardHtml(item), { reopen: () => openCard(id), back: () => openList() });
      else openList();
    }

    async function decide(id, what, question, body, trigger) {
      const item = items.get(id);
      if (!item || !(await core.confirmAction(question(item)))) return;
      await send({ path: `${PATH}/${id}/${what}`, body: body(item), keyed: false, trigger, done: "انجام شد", after: () => changed("children"), leave: () => openList() });
    }

    function openSales() {
      return C.readWindow(kit, { kind: "staff-child-sales", title: "تنظیمات زیرمجموعه", path: SALES_PATH, window: { reopen: openSales, back: () => openList() } }, (page) => {
        const draw = () => openWindow("staff-child-sales", "تنظیمات زیرمجموعه", salesHtml(page, kit.form().draft), { reopen: draw, back: () => openList() });
        openForm({ page, draft: {
          on: page.on, auto: page.auto, warn: page.warn, terms: page.terms,
          terms_on: page.terms_on, terms_button: page.terms_button, terms_again: page.terms_again,
        } }, draw);
      });
    }

    function pickWarn(days) {
      const form = kit.form();
      if (!form || !form.page) return;
      form.draft.warn = days;
      form.draw();
    }

    function submitSales(form, trigger) {
      const { on, auto, warn, terms, terms_on: isAsked, terms_button: button, terms_again: again } = kit.form().draft;
      return send({ path: SALES_PATH, body: { on: !!on, auto: !!auto, warn, terms: String(terms || "").trim(), terms_on: !!isAsked, terms_button: String(button || "").trim(), terms_again: !!again }, keyed: false, trigger, done: "ذخیره شد", leave: openSales });
    }

    const idOf = (el) => Number(el.getAttribute("data-id")) || 0;
    const actions = {
      "staff-child-requests": () => openList(1),
      "staff-child-requests-page": (el) => openList(idOf(el) || 1),
      "staff-child-request": (el) => openCard(idOf(el)),
      "staff-child-request-approve": (el) => decide(idOf(el), "approve", approveQuestion, (item) => ({ expected_amount: item.cost }), el),
      "staff-child-request-reject": (el) => decide(idOf(el), "reject", rejectQuestion, () => ({}), el),
      "staff-child-sales": openSales,
      "staff-child-sales-warn": (el) => pickWarn(idOf(el)),
    };
    return Object.freeze({ actions, forms: { "staff-child-sales": submitSales } });
  }

  root.PGMini.createChildRequestsDesk = createChildRequestsDesk;
})(typeof window === "object" ? window : globalThis);
