/* What a staff member does in «فروشگاه» of the Mini App: loads its pages, opens their windows and sends the changes. The
   markup is in staff-store.js; windows, forms and sending are the desk's (staff-desk.js, ``kit``). */
(function (root) {
  "use strict";

  const { core, render: R, rows, store: S } = root.PGMini;
  const { num } = core;

  const BASE = "/api/mini/staff/";
  const PERCENT_MAX = 100;
  const PHOTO_MAX = 10 * 1024 * 1024;
  const PHOTO_TYPES = ["image/jpeg", "image/png", "image/webp"];
  // The answers a shop's page keeps; ``add`` is the «+» of its header, ``web`` its part of the web panel.
  const PAGES = {
    plans: { title: "پلن‌ها", url: "plans", html: (page) => S.plansHtml(page.items), icon: "plans", empty: "هنوز پلنی ندارید." },
    discounts: { title: "تخفیف‌ها", url: "discounts", html: (page) => S.discountsHtml(page.items), icon: "discounts", empty: "هنوز تخفیفی نساخته‌اید.", add: ["تخفیف جدید", "staff-discount-new"] },
    gifts: { title: "کد هدیه", url: "gift-codes", html: (page) => S.codesHtml(page.items), icon: "gift", empty: "هنوز کدی نساخته‌اید.", add: ["کد جدید", "staff-code-new"], web: "gift_codes" },
    broadcasts: { title: "پیام گروهی", url: "broadcasts", html: (page) => S.broadcastsHtml(page.items), icon: "megaphone", empty: "هنوز پیام گروهی نفرستاده‌اید.", add: ["پیام جدید", "staff-broadcast-new"], web: "broadcast" },
    nodes: { title: "نودها", url: "nodes", html: (page) => S.nodesHtml(page), icon: "nodes", empty: "نودی پیدا نشد." },
    store: { title: "فروشگاه", url: "store" },
  };

  // The areas that show a part of an answer beside its own page.
  const SHOWN_IN = { store: ["store", "settings"], nodes: ["nodes", "settings"] };

  /** ``kit``: { host, send, openForm, form, openWindow, finish, opener, changed, webPageHtml } of the desk. */
  function createStoreDesk(kit) {
    const { host, send, openForm, openWindow, finish, opener, changed } = kit;
    const pages = {};

    /* ---------- pages ---------- */

    function pageOf(name) {
      if (!pages[name]) pages[name] = { status: "", data: null, seq: 0 };
      return pages[name];
    }

    /** Read every page again on its next drawing; what is shown stays until then. */
    function forget() {
      Object.values(pages).forEach((page) => Object.assign(page, { status: "", seq: page.seq + 1 }));
    }

    async function load(name) {
      const page = pageOf(name);
      const seq = page.seq + 1;
      Object.assign(page, { status: "loading", seq });
      let next;
      try {
        next = { status: "ready", data: await core.api(BASE + PAGES[name].url) };
      } catch (err) {
        next = { status: "error", error: err.message, data: null };
      }
      if (page.seq !== seq) return;
      Object.assign(page, next);
      if ((SHOWN_IN[name] || [name]).includes(host.state.view)) host.render();
    }

    /** The page's answer, read when it is missing: null while it is on its way for the first time or failed. */
    function ensure(name) {
      const page = pageOf(name);
      if (!page.status) load(name);
      return page.data;
    }

    /** The page's answer for a window opened from elsewhere; throws the server's words. */
    async function read(name) {
      const page = pageOf(name);
      if (page.status !== "ready") Object.assign(page, { data: await core.api(BASE + PAGES[name].url), status: "ready", seq: page.seq + 1 });
      return page.data;
    }

    function storeHtml() {
      const data = ensure("store");
      if (!data) return pageOf("store").status === "error" ? R.errorHtml(pageOf("store").error, "staff-list-retry") : R.loadingHtml(3);
      return S.storeHtml(data);
    }

    /** The settings that are changed here; the rows of the web panel stand without them when they cannot be read. */
    function settingsHtml() {
      const data = ensure("store");
      if (!data) return pageOf("store").status === "error" ? R.errorHtml(pageOf("store").error, "staff-list-retry") : R.loadingHtml(3);
      return S.settingsHtml(data, data.nodes ? ensure("nodes") : null);
    }

    function addButtonHtml(name) {
      const { add } = PAGES[name];
      const data = pageOf(name).data;
      return add && data && !data.closed ? R.headButtonHtml("plus", add[0], add[1]) : "";
    }

    function pageHtml(name) {
      const spec = PAGES[name];
      const data = ensure(name);
      if (!data) return pageOf(name).status === "error" ? R.errorHtml(pageOf(name).error, "staff-list-retry") : R.loadingHtml(3);
      const note = data.closed ? R.noteHtml(data.closed) : "";
      return note + (data.items.length ? spec.html(data) : R.emptyHtml(spec.icon, spec.empty)) + kit.webPageHtml(spec.web || name);
    }

    function find(name, id) {
      const { data } = pageOf(name);
      return ((data && data.items) || []).find((item) => Number(item.id) === id) || null;
    }

    /** A record of a page in its window. Drawn again it shows the row as it is now. */
    function openItem({ name, kind, title, html }, id, back) {
      const item = find(name, id);
      const reopen = () => openItem({ name, kind, title, html }, id, back);
      if (item) openWindow(kind, title(item), html(item), { reopen, back });
      else host.closeSheet();
    }

    const ITEMS = {
      plan: { name: "plans", kind: "staff-plan", title: () => "پلن", html: S.planHtml },
      code: { name: "gifts", kind: "staff-code", title: () => "کد هدیه", html: S.codeHtml },
      discount: { name: "discounts", kind: "staff-discount", title: (d) => d.title, html: S.discountHtml },
      broadcast: { name: "broadcasts", kind: "staff-broadcast", title: () => "پیام گروهی", html: S.broadcastHtml },
      node: { name: "nodes", kind: "staff-node", title: (n) => n.name, html: S.nodeHtml },
    };

    /** Keep the form's button off while the photo goes up, so a second tap does not send it again. */
    async function withButton(trigger, work) {
      if (trigger) trigger.disabled = true;
      try {
        return await work();
      } finally {
        if (trigger) trigger.disabled = false;
      }
    }

    /** One yes, then one change whose window closes with the answer; the page under it is read again. */
    async function ask({ question, ...request }) {
      if (question && !(await core.confirmAction(question))) return;
      await send({ keyed: false, after: () => changed(), leave: () => host.closeSheet(), ...request });
    }

    /* ---------- switches ---------- */

    async function turnSwitch(code, trigger) {
      const { data } = pageOf("store");
      const item = data && data.switches.find((s) => s.code === code);
      if (!item) return;
      await ask({
        question: item.ask, path: `store/switches/${code}`, body: { on: !item.on }, trigger, done: `${item.label} ${item.on ? "خاموش" : "روشن"} شد`,
        leave: () => {},
      });
    }

    /* ---------- plans ---------- */

    const PLAN_FIELDS = ["name", "price", "days", "gb", "sort"];

    function openPlanEdit(id, back) {
      const plan = find("plans", id);
      if (!plan) return;
      const was = { name: plan.name, price: String(plan.price), days: String(plan.days), gb: String(plan.gigabytes || 0), sort: String(plan.sort) };
      const draw = () => openWindow("staff-plan-edit", "ویرایش پلن", S.planFormHtml(kit.form().draft), { reopen: draw, back });
      openForm({ id, back, was, draft: { ...was } }, draw);
    }

    function submitPlan(form, trigger) {
      const { id, was, draft } = kit.form();
      // Only what was changed is sent, so an edit made meanwhile in the panel is not put back.
      const body = Object.fromEntries(PLAN_FIELDS.filter((key) => draft[key].trim() !== was[key]).map((key) => [key, draft[key].trim()]));
      if (!Object.keys(body).length) return core.toast("چیزی تغییر نکرده است", "err");
      if (Object.values(body).includes("")) return core.toast("هیچ خانه‌ای نباید خالی بماند", "err");
      return ask({ path: `plans/${id}`, body, trigger, done: "پلن ذخیره شد" });
    }

    function switchPlan(id, trigger) {
      const plan = find("plans", id);
      if (!plan) return undefined;
      const question = plan.on ? `پلن «${plan.name}» خاموش شود؟ دیگر فروخته نمی‌شود و سرویس‌های خریده‌شده می‌مانند.` : `پلن «${plan.name}» برای فروش روشن شود؟`;
      return ask({ question, path: `plans/${id}/switch`, body: { on: !plan.on }, trigger, done: plan.on ? "پلن خاموش شد" : "پلن روشن شد" });
    }

    function copyPlan(id, trigger) {
      const plan = find("plans", id);
      if (!plan) return undefined;
      return ask({
        question: `یک کپی از «${plan.name}» ساخته شود؟ کپی خاموش است تا خودتان ویرایش و روشنش کنید.`, path: `plans/${id}/copy`, keyed: true, trigger, done: "کپی ساخته شد",
      });
    }

    /* ---------- gift codes ---------- */

    /** The figure of a percent or of an amount; null, after saying why, when it is not one. */
    function readFigure(isPercent, percent, money) {
      const value = core.parseAmount(isPercent ? percent : money);
      if (value && (!isPercent || value <= PERCENT_MAX)) return value;
      core.toast(isPercent ? `درصد را از ۱ تا ${num(PERCENT_MAX)} وارد کنید` : "مبلغ را وارد کنید", "err");
      return null;
    }

    function openNewCode() {
      const draw = () => openWindow("staff-code-new", "کد هدیهٔ جدید", S.codeFormHtml(kit.form().draft), { reopen: draw });
      openForm({ modes: ["wallet", "discount"], draft: { mode: "wallet" } }, draw);
    }

    function submitCode(form, trigger) {
      const { draft } = kit.form();
      const value = readFigure(draft.mode === "discount", draft.percent, draft.money);
      if (!value) return undefined;
      const body = { kind: draft.mode, value: String(value), code: draft.code || "", max_uses: draft.max_uses || "", per_user: draft.per_user || "", days: draft.days || "", note: draft.note || "" };
      return ask({ path: "gift-codes", body, keyed: true, trigger, done: "کد ساخته شد" });
    }

    function switchCode(id, trigger) {
      const code = find("gifts", id);
      if (!code) return undefined;
      return ask({
        question: code.on ? `کد ${code.code} خاموش شود؟ دیگر کسی نمی‌تواند از آن استفاده کند.` : `کد ${code.code} دوباره روشن شود؟`,
        path: `gift-codes/${id}/switch`, body: { on: !code.on }, trigger, done: code.on ? "کد خاموش شد" : "کد روشن شد",
      });
    }

    /* ---------- discounts ---------- */

    /** A form that needs the page's answer first (it may be opened from the home). */
    async function openWithPage(name, kind, title, open) {
      const reopen = () => openWithPage(name, kind, title, open);
      if (pageOf(name).status === "ready") {
        open(pageOf(name).data);
        return;
      }
      const seq = openWindow(kind, title, R.loadingHtml(3), { reopen });
      try {
        const data = await read(name);
        if (seq === host.state.sheetSeq) open(data);
      } catch (err) {
        host.setSheetBody(seq, R.errorHtml(err.message, "staff-reopen"));
      }
    }

    function openNewDiscount() {
      return openWithPage("discounts", "staff-discount-new", "تخفیف جدید", (page) => {
        const draw = () => {
          const { draft } = kit.form();
          return openWindow("staff-discount-new", "تخفیف جدید", S.discountFormHtml(draft, S.targetLabel(page, draft.target)), { reopen: draw });
        };
        openForm({ page, modes: ["percent", "amount"], draft: { mode: "percent", target: "fixed", notify: false } }, draw);
      });
    }

    function openTargets() {
      const { page, draft, draw } = kit.form() || {};
      if (page) openWindow("staff-discount-target", "تخفیف برای", S.targetsHtml(page, draft.target), { reopen: openTargets, back: draw });
    }

    /** An answer of a window opened from a form: kept in the draft, and the form is back. */
    function answer(name, value) {
      const form = kit.form();
      if (!form || !form.draft) return;
      form.draft[name] = value;
      form.draw();
    }

    function submitDiscount(form, trigger) {
      const { page, draft } = kit.form();
      const isPercent = draft.mode === "percent";
      if (!String(draft.title || "").trim()) return core.toast("عنوان تخفیف را بنویسید", "err");
      const value = readFigure(isPercent, draft.percent, draft.money);
      if (!value) return undefined;
      const [scope, target] = draft.target.split(":");
      const hours = core.parseAmount(draft.hours);
      const size = isPercent ? `${num(value)}٪` : core.money(value);
      const question = `${size} تخفیف برای «${S.targetLabel(page, draft.target)}» ${hours ? `به مدت ${num(hours)} ساعت` : "بدون زمان پایان"} شروع شود؟${draft.notify ? " به مشتری‌ها هم پیام فرستاده می‌شود." : ""}`;
      return ask({
        question, path: "discounts", keyed: true, trigger, done: "تخفیف شروع شد",
        body: { title: draft.title.trim(), kind: draft.mode, value: String(value), scope, target: target ? Number(target) : null, hours: draft.hours || "", notify: !!draft.notify },
      });
    }

    function stopDiscount(id, trigger) {
      const discount = find("discounts", id);
      if (!discount) return undefined;
      return ask({ question: `تخفیف «${discount.title}» همین حالا متوقف شود؟ قیمت‌ها به حالت قبل برمی‌گردند.`, path: `discounts/${id}/stop`, trigger, done: "تخفیف متوقف شد" });
    }

    /* ---------- group messages ---------- */

    function openNewBroadcast() {
      return openWithPage("broadcasts", "staff-broadcast-new", "پیام جدید", (page) => {
        if (page.closed) {
          openWindow("staff-broadcast-new", "پیام جدید", R.noteHtml(page.closed), {});
          return;
        }
        const draw = () => {
          const { draft, count } = kit.form();
          return openWindow("staff-broadcast-new", "پیام جدید", S.broadcastFormHtml(draft, segmentOf(page, draft.segment), count), { reopen: draw });
        };
        openForm({ page, count: null, draft: { segment: "all", text: "", photo: null, buttons: [] } }, draw);
        countAudience();
      });
    }

    function segmentOf(page, id) {
      return page.segments.find((s) => s.id === id) || page.segments[0];
    }

    async function countAudience() {
      const form = kit.form();
      const { segment } = form.draft;
      form.count = null;
      let count;
      try {
        count = Number((await core.api(`${BASE}broadcasts/audience?segment=${encodeURIComponent(segment)}`)).count) || 0;
      } catch (err) {
        core.toast(err.message, "err");
        return;
      }
      if (kit.form() !== form || form.draft.segment !== segment) return;
      form.count = count;
      const place = host.state.sheet && host.state.sheet.kind === "staff-broadcast-new" ? host.doc.getElementById("staff-after") : null;
      if (place) place.innerHTML = S.audienceHtml(count);
    }

    function openSegments() {
      const { page, draft, draw } = kit.form() || {};
      if (page) openWindow("staff-segment", "گیرنده‌ها", S.segmentsHtml(page.segments, draft.segment), { reopen: openSegments, back: draw });
    }

    function pickSegment(id) {
      answer("segment", id);
      countAudience();
    }

    /* The photo waits in the draft and goes up with the message, so one that is never sent leaves nothing behind. */
    function pickPhoto(el) {
      const file = el.files && el.files[0];
      if (!file || !kit.form()) return;
      if (!PHOTO_TYPES.includes(file.type) || file.size > PHOTO_MAX) {
        core.toast("فقط عکس JPG، PNG یا WebP تا ۱۰ مگابایت", "err");
        el.value = "";
        return;
      }
      answer("photo", file);
    }

    function openButtons() {
      const { page, draft, draw } = kit.form() || {};
      if (page) openWindow("staff-msg-buttons", "دکمه‌های زیر پیام", S.buttonsHtml(page, draft.buttons), { reopen: openButtons, back: draw });
    }

    function toggleButton(id) {
      const { page, draft } = kit.form() || {};
      if (!page) return;
      const has = draft.buttons.includes(id);
      if (!has && draft.buttons.length >= page.buttons_max) {
        core.toast(`حداکثر ${num(page.buttons_max)} دکمه`, "err");
        return;
      }
      draft.buttons = has ? draft.buttons.filter((key) => key !== id) : [...draft.buttons, id];
      openButtons();
    }

    /** The name the server gave the photo; kept with the draft, so a second try sends the same message. */
    async function uploadPhoto(draft) {
      if (!draft.photo) return "";
      if (draft.sentPhoto !== draft.photo) {
        draft.photoName = (await core.api(`${BASE}broadcasts/photo`, { method: "POST", raw: draft.photo })).photo;
        draft.sentPhoto = draft.photo;
      }
      return draft.photoName;
    }

    async function submitBroadcast(form, trigger) {
      const { count, draft } = kit.form();
      const text = String(draft.text || "").trim();
      if (!text && !draft.photo) return core.toast("متن پیام را بنویسید", "err");
      if (count === 0) return core.toast("کسی در این گروه نیست", "err");
      if (count === null) return core.toast("تعداد گیرنده هنوز شمرده نشده؛ یک لحظه صبر کنید", "err");
      if (!(await core.confirmAction(`این پیام برای ${num(count)} نفر فرستاده شود؟ تا ۴۸ ساعت می‌توانید پاکش کنید.`))) return undefined;
      let photo;
      try {
        photo = await withButton(trigger, () => uploadPhoto(draft));
      } catch (err) {
        return core.toast(err.message, "err");
      }
      return ask({
        path: "broadcasts", body: { text, segment: draft.segment, buttons: draft.buttons, photo }, keyed: true, trigger, done: "پیام در صف ارسال رفت",
      });
    }

    function stopBroadcast(id, trigger) {
      return ask({ question: "ارسال این پیام متوقف شود؟ پیام‌های فرستاده‌شده می‌مانند تا خودتان پاکشان کنید.", path: `broadcasts/${id}/stop`, trigger, done: "ارسال متوقف شد" });
    }

    function takeBackBroadcast(id, trigger) {
      const message = find("broadcasts", id);
      if (!message) return undefined;
      return ask({ question: `این پیام از ${num(message.reachable)} چت پاک شود؟ این کار برگشت ندارد.`, path: `broadcasts/${id}/take-back`, trigger, done: "پیام از چت‌ها پاک می‌شود" });
    }

    /* ---------- nodes ---------- */

    function reconnectNode(id, trigger) {
      const node = find("nodes", id);
      if (!node) return undefined;
      return ask({ question: `نود «${node.name}» دوباره وصل شود؟ اتصال کاربران آن چند لحظه قطع می‌شود.`, path: `nodes/${id}/reconnect`, trigger, done: "درخواست اتصال فرستاده شد" });
    }

    /* ---------- what the desk routes here ---------- */

    const idOf = (el) => {
      const n = Number(el.getAttribute("data-id"));
      return Number.isInteger(n) && n > 0 ? n : 0;
    };
    const pickOf = (el) => String(el.getAttribute("data-id") || "");

    const actions = {
      "staff-switch": (el) => turnSwitch(String(el.getAttribute("data-code") || ""), el),
      "staff-plan": (el) => openItem(ITEMS.plan, idOf(el), opener()),
      "staff-plan-edit": (el) => openPlanEdit(idOf(el), opener()),
      "staff-plan-switch": (el) => switchPlan(idOf(el), el),
      "staff-plan-copy": (el) => copyPlan(idOf(el), el),
      "staff-code": (el) => openItem(ITEMS.code, idOf(el), opener()),
      "staff-code-new": () => openNewCode(),
      "staff-code-switch": (el) => switchCode(idOf(el), el),
      "staff-discount": (el) => openItem(ITEMS.discount, idOf(el), opener()),
      "staff-discount-new": () => openNewDiscount(),
      "staff-discount-target": () => openTargets(),
      "staff-discount-target-pick": (el) => answer("target", pickOf(el)),
      "staff-discount-stop": (el) => stopDiscount(idOf(el), el),
      "staff-broadcast": (el) => openItem(ITEMS.broadcast, idOf(el), opener()),
      "staff-broadcast-new": () => openNewBroadcast(),
      "staff-segment": () => openSegments(),
      "staff-segment-pick": (el) => pickSegment(pickOf(el)),
      "staff-photo-drop": () => answer("photo", null),
      "staff-msg-buttons": () => openButtons(),
      "staff-msg-button": (el) => toggleButton(pickOf(el)),
      "staff-msg-buttons-done": () => kit.form() && kit.form().draw(),
      "staff-broadcast-take-back": (el) => takeBackBroadcast(idOf(el), el),
      "staff-broadcast-stop": (el) => stopBroadcast(idOf(el), el),
      "staff-node": (el) => openItem(ITEMS.node, idOf(el), opener()),
      "staff-node-reconnect": (el) => reconnectNode(idOf(el), el),
    };
    const forms = {
      "staff-plan": submitPlan, "staff-code": submitCode, "staff-discount": submitDiscount, "staff-broadcast": submitBroadcast,
    };

    const inputs = { "staff-photo": pickPhoto };

    return Object.freeze({ actions, forms, inputs, storeHtml, settingsHtml, pageHtml, addButtonHtml, forget });
  }

  /** The screens below «فروشگاه», with their titles. */
  const STORE_VIEWS = Object.freeze(Object.fromEntries(Object.entries(PAGES).filter(([name]) => name !== "store").map(([name, page]) => [name, page.title])));

  root.PGMini.createStoreDesk = createStoreDesk;
  root.PGMini.STORE_VIEWS = STORE_VIEWS;
})(typeof window === "object" ? window : globalThis);
