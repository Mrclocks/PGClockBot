/* «زیرمجموعه‌ها» of a representative in the Mini App: the list, one sub-representative with everything that can be changed,
   and a new one. The markup is pure functions that return escaped HTML; sending is the desk's (staff-desk.js, ``kit``). */
(function (root) {
  "use strict";

  const { core, render: R, rows, people: P } = root.PGMini;
  const { esc, num } = core;
  const { rowHtml, listHtml } = rows;

  const BASE = "/api/mini/staff/";
  const DAYS_MAX = 3650;
  const size = (gb) => (gb ? `${num(gb)} گیگ` : "نامحدود");
  const people = (users) => (users ? `${num(users)} کاربر` : "نامحدود");

  /* ---------- markup ---------- */

  function rowsHtml(items) {
    return listHtml("", items.map((c) => rowHtml({
      title: c.name || c.username, dir: "auto", sub: c.name ? c.username : "", value: c.gigabytes ? `${num(c.sold)} از ${num(c.gigabytes)} گیگ` : "",
      word: c.state, wordTone: c.tone, action: "staff-child", attrs: { id: Number(c.id) || 0 },
    })), "زیرمجموعه‌ها");
  }

  function factsHtml(c) {
    const id = Number(c.id) || 0;
    const go = (action, on = true) => (on ? { action, attrs: { id } } : {});
    return listHtml("", [
      R.copyFactHtml("نام کاربری", c.username),
      rowHtml({ title: "حجم", value: c.is_payg ? "به‌اندازهٔ مصرف" : size(c.gigabytes), fact: true, ...go("staff-child-share") }),
      c.period > 0 && rowHtml({ title: "فقط این دوره", value: size(c.period), fact: true, ...go("staff-child-share") }),
      rowHtml({ title: "سقف کاربر", value: people(c.users), fact: true, ...go("staff-child-share") }),
      c.plan && rowHtml({ title: "پلن", valueHtml: `<bdi dir="auto">${esc(c.plan)}</bdi>`, fact: true }),
      rowHtml({ title: "پایان زمان", value: c.ends_at ? core.formatDate(c.ends_at) : "با پلن شما", fact: true, ...go("staff-child-end", c.in_family) }),
      c.groups.length && rowHtml({ title: "گروه‌ها", value: `${num(c.groups.filter((g) => g.on).length)} از ${num(c.groups.length)}`, fact: true, ...go("staff-child-groups") }),
      c.permissions.length && rowHtml({ title: "دسترسی‌ها", value: `${num(chosen(c.permissions).length)} از ${num(allPermissions(c.permissions).length)}`, fact: true, ...go("staff-child-perms") }),
      rowHtml({ title: "فروخته‌شده", value: `${num(c.sold)} گیگ`, fact: true }),
      rowHtml({ title: "تلگرام", value: c.has_telegram ? "وصل است" : "وصل نیست", fact: true, ...go("staff-child-link", c.is_on && !c.has_telegram) }),
    ], "مشخصات زیرمجموعه");
  }

  function cardHtml(c) {
    const button = (action, icon, label, tone = "ghost") => P.buttonHtml(action, c.id, icon, label, tone);
    const buttons = [
      c.in_family && c.plans.length > 0 && button("staff-child-renew", "refresh", "تمدید"),
      c.unsold > 0 && button("staff-child-back", "undo", "پس گرفتن حجم"),
      c.is_on && button("staff-child-login", "key", "رمز تازه"),
      c.is_on ? button("staff-child-switch", "power", "غیرفعال کردن", "is-soft-danger") : button("staff-child-switch", "power", "فعال کردن"),
      button("staff-child-remove", "trash", "حذف", "is-soft-danger"),
    ].filter(Boolean);
    return P.whoLineHtml(c.name || c.username, [], c.state) + (c.refusal ? R.noteHtml(c.refusal) : "") + (c.earlier_note ? R.noteHtml(c.earlier_note) : "")
      + factsHtml(c) + `<div class="btn-row">${buttons.join("")}</div>`;
  }

  /** The most that can be given now, as the hint of a field. */
  function most(room, key, unit) {
    return room && room[key] !== null && room[key] !== undefined ? `حداکثر ${num(room[key])} ${unit}` : "";
  }

  function priceNote(offer) {
    if (!offer) return "";
    return offer.price ? `هر گیگ تازه ${core.money(offer.price)}، همان لحظه از کیف پول شما. برگشت ندارد.` : "پلن شما قیمت جدا برای هر گیگ ندارد؛ حجم را نمی‌شود بیشتر کرد.";
  }

  function volumeFieldsHtml(draft, room, offer, hasPeriod = false) {
    return P.fieldHtml({ name: "gb", label: hasPeriod ? "حجم ثابت" : "حجم", value: draft.gb, unit: "گیگ", numeric: true, max: 9, hint: most(room, "gb", "گیگ") || priceNote(offer) })
      + (hasPeriod ? P.fieldHtml({ name: "period", label: "حجم این دوره", value: draft.period, unit: "گیگ", numeric: true, max: 9, placeholder: "ندارد", hint: "جدا از حجم ثابت؛ با تمدید اشتراک شما برمی‌گردد." }) : "")
      + P.fieldHtml({ name: "users", label: "سقف کاربر", value: draft.users, unit: "کاربر", numeric: true, max: 9, placeholder: "نامحدود", hint: most(room, "users", "کاربر") });
  }

  function checksHtml(items, prefix, draft) {
    return items.map((item) => P.checkHtml(prefix + item.id, item.label, draft[prefix + item.id])).join("");
  }

  function shareHtml(card, draft) {
    return `<form data-form="staff-child-share">${card.note ? R.noteHtml(card.note) : ""}<div class="form-card">${volumeFieldsHtml(draft, card.room, card.offer, card.has_period)}</div>${P.submitHtml("check", "ذخیره")}</form>`;
  }

  /** Packages to choose from; ``amount`` is what giving one costs a representative that pays per gigabyte. */
  function planChoicesHtml(plans, current, other) {
    const items = plans.map((plan) => ({ id: plan.id, label: [plan.label, P.planSizeText(plan), plan.amount ? core.money(plan.amount) : ""].filter(Boolean).join(" · ") }));
    return rows.choicesHtml("پلن", other ? [...items, { id: 0, label: other }] : items, current, "staff-child-pick-plan");
  }

  function renewHtml(card, draft) {
    return `<form data-form="staff-child-renew"><p class="lead">${esc(card.renew_effect)}</p>${planChoicesHtml(card.plans, draft.plan)}${P.submitHtml("refresh", "تمدید")}</form>`;
  }

  function endHtml(draft) {
    return `<form data-form="staff-child-end"><p class="lead">با رسیدن پایان، فروشش بسته و سه روز بعد سرویس مشتریانش قطع می‌شود.</p><div class="form-card">
      ${P.fieldHtml({ name: "days", label: "زمان مانده", value: draft.days, unit: "روز", numeric: true, max: 4, placeholder: "بدون پایان جدا", hint: "خالی یعنی تا پایان پلن شما." })}</div>${P.submitHtml("check", "ذخیره")}</form>`;
  }

  function groupsHtml(card, draft) {
    return `<form data-form="staff-child-groups"><p class="lead">فقط در این گروه‌ها سرویس می‌سازد. سرویس‌های قبلی در گروه خودشان می‌مانند.</p>
      <div class="form-card">${checksHtml(card.groups, "g_", draft)}</div>${P.submitHtml("check", "ذخیره")}</form>`;
  }

  function permissionsHtml(card, draft) {
    return `<form data-form="staff-child-perms"><p class="lead">فقط دسترسی‌هایی که خودتان دارید اینجاست.</p>
      ${card.permissions.map((group) => rows.groupHtml(group.title, `<div class="form-card">${checksHtml(group.items, "p_", draft)}</div>`)).join("")}${P.submitHtml("check", "ذخیره")}</form>`;
  }

  function removeHtml(card, draft) {
    return `<form data-form="staff-child-remove"><p class="lead">${esc(card.remove_effect)}</p><div class="form-card">
      ${P.reasonFieldHtml(draft.reason, "برای خود زیرمجموعه فرستاده می‌شود.")}</div>${P.submitHtml("trash", "حذف زیرمجموعه", "is-soft-danger")}</form>`;
  }

  function newHtml(page, draft) {
    const byHand = !draft.plan;
    return `<form data-form="staff-child-new">${page.note ? R.noteHtml(page.note) : ""}<div class="form-card">
      ${P.fieldHtml({ name: "username", label: "نام کاربری", value: draft.username, max: 64, dir: "ltr", hint: "انگلیسی و عدد؛ بعداً عوض نمی‌شود." })}
      ${byHand ? volumeFieldsHtml(draft, page.room, page.offer) : ""}</div>
      ${page.plans.length ? planChoicesHtml(page.plans, draft.plan, "حجم و گروه دلخواه") : ""}
      ${byHand && page.groups.length ? rows.groupHtml("گروه‌ها", `<div class="form-card">${checksHtml(page.groups, "g_", draft)}</div>`) : ""}${P.submitHtml("plus", "ساخت زیرمجموعه")}</form>`;
  }

  function linkNote(minutes) {
    return `لینک تا ${num(minutes)} دقیقه کار می‌کند. هر کسی آن را باز کند صاحب این نمایندگی در تلگرام می‌شود.`;
  }

  function loginHtml(login) {
    return (login.note ? R.noteHtml(login.note) : "") + R.noteHtml("رمز فقط همین یک بار دیده می‌شود؛ کپی کنید و فقط برای خودش بفرستید.", { danger: true })
      + listHtml("", [
        login.web_url && R.copyFactHtml("وب‌پنل", login.web_url), R.copyFactHtml("نام کاربری", login.username), R.copyFactHtml("رمز", login.password),
        login.pg_url && R.copyFactHtml("پاسارگارد", login.pg_url),
      ], "اطلاعات ورود") + (login.telegram_url ? linkHtml(login) : "");
  }

  function linkHtml({ telegram_url: url, minutes }) {
    return listHtml("اتصال تلگرام", [R.copyFactHtml("لینک", url)]) + `<p class="muted sm">${esc(linkNote(minutes))}</p>`;
  }

  /* ---------- what the forms hold ---------- */

  const allPermissions = (groups) => groups.flatMap((group) => group.items);
  const chosen = (groups) => allPermissions(groups).filter((item) => item.on);
  const draftOf = (items, prefix) => Object.fromEntries(items.map((item) => [prefix + item.id, !!item.on]));
  const ticked = (items, prefix, draft) => items.filter((item) => draft[prefix + item.id]).map((item) => item.id);

  /** Read a window's answer; ``draw`` gets it, unless another window was opened meanwhile. */
  async function readWindow({ host, openWindow }, { kind, title, path, window }, draw) {
    const seq = openWindow(kind, title, R.loadingHtml(3), window);
    try {
      const data = await core.api(BASE + path);
      if (seq === host.state.sheetSeq) draw(data, seq);
    } catch (err) {
      host.setSheetBody(seq, R.errorHtml(err.message, "staff-reopen"));
    }
  }

  /** ``kit``: { host, send, openForm, form, openWindow, opener, changed } of the desk. */
  function createChildrenDesk(kit) {
    const { host, send, openForm, openWindow, opener, changed } = kit;
    const cards = new Map();

    function openCard(id, back) {
      if (!id) return undefined;
      return readWindow(kit, { kind: "staff-child", title: "زیرمجموعه", path: `children/${id}`, window: { reopen: () => openCard(id, back), back } }, (card, seq) => {
        cards.set(id, card);
        host.setSheetBody(seq, cardHtml(card));
      });
    }

    /** One of the card's own forms; ``draft`` starts it filled in from the card. */
    function openOn(id, { kind, title, html, draft }) {
      const card = cards.get(id);
      if (!card) return;
      const back = () => openCard(id);
      const draw = () => openWindow(kind, title, html(card, kit.form().draft), { reopen: draw, back });
      openForm({ id, card, back, draft: draft(card) }, draw);
    }

    const FORMS = {
      share: { kind: "staff-child-share", title: "حجم و کاربر", html: shareHtml, draft: (c) => ({ gb: String(c.fixed || ""), period: String(c.period || ""), users: String(c.users || "") }) },
      renew: { kind: "staff-child-renew", title: "تمدید", html: renewHtml, draft: (c) => ({ plan: c.plans.length ? c.plans[0].id : 0 }) },
      end: { kind: "staff-child-end", title: "زمان", html: (c, draft) => endHtml(draft), draft: (c) => ({ days: String(c.days || "") }) },
      groups: { kind: "staff-child-groups", title: "گروه‌ها", html: groupsHtml, draft: (c) => draftOf(c.groups, "g_") },
      perms: { kind: "staff-child-perms", title: "دسترسی‌ها", html: permissionsHtml, draft: (c) => draftOf(allPermissions(c.permissions), "p_") },
      remove: { kind: "staff-child-remove", title: "حذف زیرمجموعه", html: removeHtml, draft: () => ({ reason: "" }) },
    };

    /** One change of a sub-representative; its card is read again afterwards. */
    function change({ id, path, body, trigger, done, leave }) {
      return send({ path: `children/${id}/${path}`, body, keyed: false, trigger, done, after: () => changed("children"), leave: leave || (() => openCard(id)) });
    }

    async function ask(question, request) {
      if (await core.confirmAction(question)) await change(request);
    }

    /* ---------- forms ---------- */

    /** The typed volume and cap; null, after saying why, when they are not numbers. */
    function readShare({ gb, users }) {
      const volume = core.parseAmount(gb);
      const cap = String(users || "").trim() ? core.parseAmount(users) : 0;
      if (volume && cap !== null && (cap || !String(users || "").trim())) return { gb: volume, users: cap || 0 };
      core.toast(volume ? "سقف کاربر را عدد بنویسید یا خالی بگذارید" : "حجم را وارد کنید", "err");
      return null;
    }

    /** Volume that costs money says so first; the price shown goes along, so a changed one is refused. */
    const priced = (offer, share) => paid(share, offer ? Math.max(0, share.gb - offer.paid) * offer.price : null);

    /** ``amount`` is null where nothing is charged. */
    async function paid(body, amount) {
      if (amount === null) return body;
      if (amount && !(await core.confirmAction(`${core.money(amount)} همین حالا از کیف پول شما کم شود؟ این پول برگشت ندارد.`))) return null;
      return { ...body, expected_amount: amount };
    }

    function pickPlan(id) {
      const form = kit.form();
      if (!form) return;
      form.draft.plan = id;
      form.draw();
    }

    async function submitRenew(form, trigger) {
      const { id, card, draft } = kit.form();
      const plan = card.plans.find((item) => item.id === draft.plan);
      const body = plan && (await paid({ plan: plan.id, generation: card.generation }, plan.amount));
      if (body) await change({ id, path: "renew", body, trigger, done: "تمدید شد" });
    }

    async function submitShare(form, trigger) {
      const { id, card, draft } = kit.form();
      const share = readShare(draft);
      const period = String(draft.period || "").trim();
      const extra = /^[0۰٠]*$/.test(period) ? 0 : core.parseAmount(period);
      if (extra === null) return core.toast("حجم این دوره را عدد بنویسید یا خالی بگذارید", "err");
      const body = share && (await priced(card.offer, card.has_period ? { ...share, period_gb: extra } : share));
      if (body) await change({ id, path: "share", body, trigger, done: "حجم و کاربر ذخیره شد" });
    }

    function submitEnd(form, trigger) {
      const { id, draft } = kit.form();
      const text = String(draft.days || "").trim();
      const days = text ? core.parseAmount(text) : null;
      if (text && !(days >= 1 && days <= DAYS_MAX)) return core.toast(`زمان را از ۱ تا ${num(DAYS_MAX)} روز بنویسید`, "err");
      return change({ id, path: "end", body: { days }, trigger, done: "زمان ذخیره شد" });
    }

    function submitGroups(form, trigger) {
      const { id, card, draft } = kit.form();
      const groups = ticked(card.groups, "g_", draft);
      if (!groups.length) return core.toast("دست‌کم یک گروه را انتخاب کنید", "err");
      return change({ id, path: "groups", body: { groups }, trigger, done: "گروه‌ها ذخیره شد" });
    }

    function submitPermissions(form, trigger) {
      const { id, card, draft } = kit.form();
      return change({ id, path: "permissions", body: { permissions: ticked(allPermissions(card.permissions), "p_", draft) }, trigger, done: "دسترسی‌ها ذخیره شد" });
    }

    function submitRemove(form, trigger) {
      const { id, draft } = kit.form();
      const reason = String(draft.reason || "").trim();
      if (reason.length < 3) return core.toast("علت را بنویسید (دست‌کم ۳ حرف)", "err");
      return ask("این زیرمجموعه برای همیشه حذف شود؟", { id, path: "delete", body: { reason }, trigger, done: "زیرمجموعه حذف شد", leave: () => host.closeSheet() });
    }

    /* ---------- a new one ---------- */

    function openNew() {
      return readWindow(kit, { kind: "staff-child-new", title: "زیرمجموعهٔ جدید", path: "children/new", window: { reopen: openNew } }, (page) => {
        const draw = () => openWindow("staff-child-new", "زیرمجموعهٔ جدید", newHtml(page, kit.form().draft), { reopen: draw });
        const first = page.plans.length ? page.plans[0].id : 0;
        openForm({ page, draft: { username: "", gb: "", users: "", plan: first, ...draftOf(page.groups, "g_") } }, draw);
      });
    }

    /** Volume, users and groups typed for this one; null, after saying why, when something is missing. */
    async function readByHand(page, draft) {
      const share = readShare(draft);
      const groups = ticked(page.groups, "g_", draft);
      if (!share) return null;
      if (page.groups.length && !groups.length) {
        core.toast("دست‌کم یک گروه را انتخاب کنید", "err");
        return null;
      }
      return priced(page.offer, { groups, ...share });
    }

    async function submitNew(form, trigger) {
      const { page, draft } = kit.form();
      const username = String(draft.username || "").trim();
      if (username.length < 3) return core.toast("نام کاربری را بنویسید (دست‌کم ۳ حرف)", "err");
      const plan = page.plans.find((item) => item.id === draft.plan);
      const body = plan ? await paid({ plan: plan.id }, plan.amount) : await readByHand(page, draft);
      if (!body) return undefined;
      return send({ path: "children", body: { username, ...body }, trigger, done: "زیرمجموعه ساخته شد", after: () => changed("children"),
        leave: (res) => (res.login ? showLogin(res.login) : host.closeSheet()) });
    }

    /* ---------- login, link, switch ---------- */

    function showLogin(login, back) {
      openWindow("staff-child-login", "اطلاعات ورود", loginHtml(login), { back });
    }

    function newLogin(id, trigger) {
      return ask("رمز تازه ساخته شود؟ رمز فعلی از کار می‌افتد.", {
        id, path: "login", trigger, done: "رمز تازه ساخته شد", leave: (res) => showLogin(res.login, () => openCard(id)),
      });
    }

    function newLink(id, trigger) {
      return change({ id, path: "link", trigger, done: "لینک ساخته شد",
        leave: (res) => openWindow("staff-child-link", "اتصال تلگرام", linkHtml(res), { back: () => openCard(id) }) });
    }

    function takeBack(id, trigger) {
      const card = cards.get(id);
      return card && ask(`${num(card.unsold)} گیگ فروخته‌نشده به پلن شما برگردد؟ سرویس مشتریانش تغییر نمی‌کند.`, { id, path: "take-back", trigger, done: "حجم برگشت" });
    }

    function turn(id, trigger) {
      const card = cards.get(id);
      if (!card) return undefined;
      return ask(card.is_on ? `غیرفعال شود؟ ${card.off_effect}` : "فروش و ورود این زیرمجموعه دوباره باز شود؟",
        { id, path: "switch", body: { on: !card.is_on }, trigger, done: card.is_on ? "غیرفعال شد" : "فعال شد" });
    }

    const idOf = (el) => {
      const n = Number(el.getAttribute("data-id"));
      return Number.isInteger(n) && n > 0 ? n : 0;
    };
    const actions = {
      "staff-child": (el) => openCard(idOf(el), opener()),
      "staff-child-new": () => openNew(),
      "staff-child-pick-plan": (el) => pickPlan(Number(el.getAttribute("data-id")) || 0),
      "staff-child-back": (el) => takeBack(idOf(el), el),
      "staff-child-login": (el) => newLogin(idOf(el), el),
      "staff-child-link": (el) => newLink(idOf(el), el),
      "staff-child-switch": (el) => turn(idOf(el), el),
      ...Object.fromEntries(Object.entries(FORMS).map(([name, spec]) => [`staff-child-${name}`, (el) => openOn(idOf(el), spec)])),
    };
    const forms = {
      "staff-child-share": submitShare, "staff-child-renew": submitRenew, "staff-child-end": submitEnd, "staff-child-groups": submitGroups, "staff-child-perms": submitPermissions,
      "staff-child-remove": submitRemove, "staff-child-new": submitNew,
    };
    return Object.freeze({ actions, forms, forget: () => cards.clear() });
  }

  root.PGMini.children = Object.freeze({ rowsHtml, cardHtml, checksHtml, draftOf, ticked, readWindow });
  root.PGMini.createChildrenDesk = createChildrenDesk;
})(typeof window === "object" ? window : globalThis);
