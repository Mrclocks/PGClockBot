/* «پلن‌های زیرمجموعه» of a representative in the Mini App: the list, one package, its form, on/off and removal.
   The markup is pure functions that return escaped HTML; windows and sending are the desk's (staff-desk.js, ``kit``). */
(function (root) {
  "use strict";

  const { core, render: R, rows, people: P, children: C } = root.PGMini;
  const { esc, num } = core;
  const { rowHtml, listHtml } = rows;

  const PATH = "child-plans";

  /* ---------- markup ---------- */

  function planRow(plan) {
    return rowHtml({
      title: plan.name, dir: "auto", sub: P.planSizeText(plan), value: plan.price ? core.money(plan.price) : "رایگان",
      word: plan.on ? "" : "خاموش", action: "staff-child-plan", attrs: { id: Number(plan.id) || 0 },
    });
  }

  function listWindowHtml(page) {
    const { items } = page;
    const open = page.can_turn_on ? P.buttonHtml("staff-child-sales", 0, "gear", "فروش در ربات", "ghost") : "";
    const note = page.note ? R.noteHtml(page.note) : "";
    const add = `<div class="btn-row">${open}${P.buttonHtml("staff-child-plan-new", 0, "plus", "پلن جدید")}</div>`;
    if (!items.length) return note + R.emptyHtml("plans", "هنوز پلنی برای زیرمجموعه نساخته‌اید.") + add;
    const groups = new Map();
    items.forEach((plan) => groups.set(plan.category, [...(groups.get(plan.category) || []), planRow(plan)]));
    const named = groups.size > 1 || !groups.has("");
    return note + Array.from(groups, ([name, list]) => listHtml(named ? name || "بیرون از دسته‌ها" : `${num(items.length)} پلن`, list, "پلن‌ها")).join("") + add;
  }

  function cardHtml(plan) {
    const facts = listHtml("", [
      rowHtml({ title: "قیمت", value: plan.price ? core.money(plan.price) : "رایگان", fact: true }),
      rowHtml({ title: "حجم", value: `${num(plan.gigabytes)} گیگ`, fact: true }),
      rowHtml({ title: "سقف کاربر", value: plan.users ? `${num(plan.users)} کاربر` : "نامحدود", fact: true }),
      rowHtml({ title: "مدت", value: plan.days ? `${num(plan.days)} روز` : "با پلن شما", fact: true }),
      plan.category && rowHtml({ title: "دسته", valueHtml: `<bdi dir="auto">${esc(plan.category)}</bdi>`, fact: true }),
      rowHtml({ title: "زیرمجموعه‌ها", value: num(plan.holders), fact: true }),
    ], "مشخصات پلن");
    const buttons = [
      P.buttonHtml("staff-child-plan-edit", plan.id, "pencil", "ویرایش", "ghost"),
      plan.on ? P.buttonHtml("staff-child-plan-switch", plan.id, "power", "خاموش کردن", "is-soft-danger") : P.buttonHtml("staff-child-plan-switch", plan.id, "power", "روشن کردن"),
      !plan.holders && P.buttonHtml("staff-child-plan-remove", plan.id, "trash", "حذف", "is-soft-danger"),
    ].filter(Boolean);
    return P.whoLineHtml(plan.name, [], plan.on ? "" : "خاموش") + (plan.description ? `<p class="lead" dir="auto">${esc(plan.description)}</p>` : "")
      + facts + `<div class="btn-row">${buttons.join("")}</div>`;
  }

  function formHtml(page, draft) {
    const field = (name, label, more) => P.fieldHtml({ name, label, value: draft[name], ...more });
    const number = (name, label, unit, more) => field(name, label, { unit, numeric: true, max: 13, ...more });
    const categories = [...page.categories, { id: 0, label: "بدون دسته" }];
    return `<form data-form="staff-child-plan">${page.note ? R.noteHtml(page.note) : ""}<div class="form-card">
      ${field("name", "نام پلن", { max: 128 })}
      ${number("price", "قیمت", core.currency(), { placeholder: "رایگان" })}
      ${number("gb", "حجم", "گیگ", { hint: "موقع دادن پلن، از پلن شما کم می‌شود." })}
      ${number("users", "سقف کاربر", "کاربر", { placeholder: "نامحدود" })}
      ${number("days", "مدت", "روز", { max: 4, placeholder: "تا پایان پلن شما" })}
      ${field("description", "توضیح", { max: 255, hint: "زیر نام پلن در ربات." })}
      ${number("sort", "ترتیب نمایش", "", { max: 7, hint: "عدد کوچک‌تر بالاتر دیده می‌شود." })}</div>
      ${page.categories.length ? rows.choicesHtml("دسته", categories, draft.category, "staff-child-plan-category") : ""}
      ${page.groups.length ? rows.groupHtml("گروه‌ها", `<div class="form-card">${C.checksHtml(page.groups, "g_", draft)}</div>`) : ""}
      ${page.permissions.map((group) => rows.groupHtml(group.title, `<div class="form-card">${C.checksHtml(group.items, "p_", draft)}</div>`)).join("")}
      ${P.submitHtml("check", "ذخیره")}</form>`;
  }

  /* ---------- windows ---------- */

  const allPermissions = (page) => page.permissions.flatMap((group) => group.items);
  const shown = (value) => String(value || "");

  function draftOf(page) {
    const item = page.item || { days: 30 };
    return {
      name: shown(item.name), description: shown(item.description), price: shown(item.price), gb: shown(item.gigabytes), users: shown(item.users),
      days: shown(item.days), sort: shown(item.sort), category: Number(item.category_id) || 0, ...C.draftOf(page.groups, "g_"), ...C.draftOf(allPermissions(page), "p_"),
    };
  }

  /** ``kit``: as for ``createChildrenDesk``. */
  function createChildPlansDesk(kit) {
    const { host, send, openForm, openWindow } = kit;
    const plans = new Map();

    function openList(back) {
      return C.readWindow(kit, { kind: "staff-child-plans", title: "پلن‌های زیرمجموعه", path: PATH, window: { reopen: () => openList(back), back } }, (page, seq) => {
        plans.clear();
        page.items.forEach((plan) => plans.set(plan.id, plan));
        host.setSheetBody(seq, listWindowHtml(page));
      });
    }

    function openCard(id) {
      const plan = plans.get(id);
      if (plan) openWindow("staff-child-plan", "پلن زیرمجموعه", cardHtml(plan), { reopen: () => openCard(id), back: () => openList() });
      else openList();
    }

    function openEdit(id) {
      const [title, back] = id ? ["ویرایش پلن", () => openCard(id)] : ["پلن جدید", () => openList()];
      return C.readWindow(kit, { kind: "staff-child-plan-form", title, path: `${PATH}/${id || "new"}`, window: { reopen: () => openEdit(id), back } }, (page) => {
        const draw = () => openWindow("staff-child-plan-form", title, formHtml(page, kit.form().draft), { reopen: draw, back });
        openForm({ id, page, draft: draftOf(page) }, draw);
      });
    }

    function pickCategory(id) {
      const form = kit.form();
      if (!form || !form.page) return;
      form.draft.category = id;
      form.draw();
    }

    /** The typed numbers; an empty one is zero. Null, after saying which, when one is not a number. */
    function readNumbers(draft) {
      const numbers = {};
      for (const [name, label] of [["price", "قیمت"], ["gb", "حجم"], ["users", "سقف کاربر"], ["days", "مدت"], ["sort", "ترتیب نمایش"]]) {
        const text = shown(draft[name]).trim();
        const value = text && !/^[0۰٠]+$/.test(text) ? core.parseAmount(text) : 0;
        if (value === null || (name === "gb" && !value)) {
          core.toast(`${label} را درست بنویسید`, "err");
          return null;
        }
        numbers[name] = value;
      }
      return numbers;
    }

    const saved = (message) => ({ keyed: false, done: message, leave: () => openList() });

    function submit(form, trigger) {
      const { id, page, draft } = kit.form();
      const name = shown(draft.name).trim();
      if (!name) return core.toast("نام پلن را بنویسید", "err");
      const numbers = readNumbers(draft);
      if (!numbers) return undefined;
      const groups = C.ticked(page.groups, "g_", draft);
      if (page.groups.length && !groups.length) return core.toast("دست‌کم یک گروه را انتخاب کنید", "err");
      const body = { name, description: shown(draft.description).trim(), ...numbers, category: draft.category };
      if (page.groups.length) body.groups = groups;
      if (page.permissions.length) body.permissions = C.ticked(allPermissions(page), "p_", draft);
      return send({ path: id ? `${PATH}/${id}` : PATH, body, trigger, ...saved("پلن ذخیره شد") });
    }

    async function turn(id, trigger) {
      const plan = plans.get(id);
      if (!plan) return;
      if (plan.on && !(await core.confirmAction("خاموش شود؟ زیرمجموعه‌هایی که این پلن را دارند همچنان تمدیدش می‌کنند."))) return;
      await send({ path: `${PATH}/${id}/switch`, body: { on: !plan.on }, trigger, ...saved(plan.on ? "پلن خاموش شد" : "پلن روشن شد") });
    }

    async function remove(id, trigger) {
      if (await core.confirmAction("این پلن حذف شود؟")) await send({ path: `${PATH}/${id}/delete`, trigger, ...saved("پلن حذف شد") });
    }

    const idOf = (el) => Number(el.getAttribute("data-id")) || 0;
    const actions = {
      "staff-child-plans": () => openList(),
      "staff-child-plan": (el) => openCard(idOf(el)),
      "staff-child-plan-new": () => openEdit(0),
      "staff-child-plan-edit": (el) => openEdit(idOf(el)),
      "staff-child-plan-category": (el) => pickCategory(idOf(el)),
      "staff-child-plan-switch": (el) => turn(idOf(el), el),
      "staff-child-plan-remove": (el) => remove(idOf(el), el),
    };
    return Object.freeze({ actions, forms: { "staff-child-plan": submit } });
  }

  root.PGMini.createChildPlansDesk = createChildPlansDesk;
})(typeof window === "object" ? window : globalThis);
