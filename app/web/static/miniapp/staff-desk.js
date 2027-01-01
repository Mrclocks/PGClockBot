/* What a staff member does with customers, services, orders and payments in the Mini App: loads the lists and the
   cards, opens their windows and sends the changes. The markup is in staff-people.js and staff-money.js; app.js owns
   the page, the window and the events, and hands this file the few things it needs of them (``host``). */
(function (root) {
  "use strict";

  const { core, render: R, rows, people: P, money: M, office: O } = root.PGMini;
  const { num } = core;

  const BASE = "/api/mini/staff/";
  const SEARCH_DEBOUNCE_MS = 350;
  const SEARCH_SHOWN = 5;
  const UNKNOWN_OUTCOME = "نتیجه مشخص نشد. همین دکمه را دوباره بزنید؛ دو بار ثبت نمی‌شود.";
  const ALREADY_SENT = "این درخواست قبلاً ثبت شده بود.";
  const WAIT_STATUSES = new Set([0, 502, 503, 504]);

  // Each list: its route, how it asks for the page after the ones shown, and its words.
  const LISTS = {
    customers: {
      view: "customers", url: BASE + "customers", next: (list) => ({ page: list.page + 1 }), rows: P.customerRowsHtml,
      search: "نام، آیدی، شماره یا لینک…", icon: "users", empty: "هنوز کاربری ندارید.", none: "کاربری پیدا نشد.", more: "کاربران بیشتر",
    },
    resellers: {
      view: "customers", url: BASE + "resellers", next: (list) => ({ page: list.page + 1 }), rows: O.resellerRowsHtml,
      search: "نام یا ربات", icon: "users", empty: "هنوز نماینده‌ای ندارید.", none: "نماینده‌ای پیدا نشد.", more: "نمایندگان بیشتر",
    },
    children: {
      view: "customers", url: BASE + "children", next: (list) => ({ page: list.page + 1 }), rows: root.PGMini.children.rowsHtml,
      above: (data) => rows.listHtml("", [
        rows.rowHtml({ title: "درخواست‌های زیرمجموعه", tile: "receipt", value: data && data.waiting ? `${core.num(data.waiting)} منتظر` : "", action: "staff-child-requests" }),
        rows.rowHtml({ title: "پلن‌های زیرمجموعه", tile: "plans", action: "staff-child-plans" }),
      ], "پلن‌ها و درخواست‌ها"),
      icon: "users", empty: "هنوز زیرمجموعه‌ای ندارید.", more: "زیرمجموعه‌های بیشتر",
    },
    waiting: {
      view: "finance", url: "/api/mini/review", next: (list) => ({ after: lastId(list) }), rows: M.receiptRowsHtml,
      search: "نام یا شماره", icon: ["check", "green"], empty: "رسیدی در انتظار بررسی نیست.", none: "رسیدی پیدا نشد.", more: "رسیدهای بعدی",
    },
    orders: {
      view: "finance", url: BASE + "orders", next: (list) => ({ before: lastId(list) }), rows: M.orderRowsHtml,
      search: "نام، پلن یا شماره", icon: "cart", empty: "هنوز سفارشی ثبت نشده است.", none: "سفارشی پیدا نشد.", more: "سفارش‌های قدیمی‌تر",
    },
    payments: {
      view: "finance", url: BASE + "payments", next: (list) => ({ before: lastId(list) }), rows: M.paymentRowsHtml,
      search: "نام، مبلغ یا شماره", icon: "card", empty: "هنوز پرداختی ثبت نشده است.", none: "پرداختی پیدا نشد.", more: "پرداخت‌های قدیمی‌تر",
    },
  };

  // The tabs of «مشتری‌ها» that show one of the lists.
  const PEOPLE_LISTS = { users: "customers", resellers: "resellers", children: "children" };
  // Lists with an order to choose, and how the count over each list reads.
  const SORTED = new Set(["customers", "resellers"]);
  const COUNTED = { customers: "کاربر", resellers: "نماینده", children: "زیرمجموعه", waiting: "رسید", orders: "سفارش", payments: "پرداخت" };

  function lastId(list) {
    const last = list.items[list.items.length - 1];
    return last ? Number(last.id) || 0 : 0;
  }

  function queryText(params) {
    const text = Object.entries(params).filter(([, value]) => value !== "" && value != null)
      .map(([key, value]) => `${key}=${encodeURIComponent(value)}`).join("&");
    return text ? "?" + text : "";
  }

  /** ``host``: { doc, state, ops, render, openSheet, setSheetBody, closeSheet, guarded, changed, go }. */
  function createDesk(host) {
    const desk = {
      lists: {}, peopleTab: "users", moneyTab: "waiting", period: "week", report: null,
      cards: new Map(), services: new Map(), resellers: new Map(), found: null, theirOrders: [], image: null,
      // The change being filled in: what it is about and the text typed so far.
      form: null,
    };
    let searchTimer = null;
    // Requests whose answer never came: the same content sent again carries the same key, so it counts once.
    const unanswered = new Map();

    /* ---------- lists ---------- */

    function listOf(name) {
      if (!desk.lists[name]) desk.lists[name] = { items: [], q: "", picks: {}, status: "", seq: 0, page: 1 };
      return desk.lists[name];
    }

    /** Read the first page again on the next drawing; the search and the filter stay. */
    function forget(name) {
      const list = desk.lists[name];
      if (list) Object.assign(list, { status: "", seq: list.seq + 1 });
    }

    async function load(name, { more } = {}) {
      const spec = LISTS[name];
      const list = listOf(name);
      if (more && (list.status !== "ready" || !list.has_more)) return;
      const seq = list.seq + 1;
      Object.assign(list, { seq, status: more ? "more" : "loading" });
      if (more) drawList(name);
      const q = list.q;
      let next;
      try {
        const data = await core.api(spec.url + queryText({ q, ...list.picks, ...(more ? spec.next(list) : {}) }));
        next = {
          status: "ready", data, page: Number(data.page) || 1, has_more: !!data.has_more,
          // A later page of a long list does not count it again.
          total: more && data.total == null ? list.total : Number(data.total) || 0,
          items: more ? list.items.concat(data.items || []) : data.items || [],
        };
      } catch (err) {
        next = { status: "error", error: err.message };
        if (more) {
          next.status = "ready";
          core.toast(err.message, "err");
        }
      }
      if (list.seq !== seq) return;
      Object.assign(list, next);
      if (host.state.view === spec.view) drawList(name);
    }

    function listBodyHtml(name) {
      const spec = LISTS[name];
      const list = listOf(name);
      if (list.status === "error") return R.errorHtml(list.error, "staff-list-retry");
      if (!list.data) return R.loadingHtml(3);
      const filtered = !!list.q || Object.values(list.picks).some(Boolean);
      const order = SORTED.has(name) ? pickLabel(list, "sorts", "sort") : "";
      const most = list.data.limit ? ` از ${num(list.data.limit)}` : "";
      const line = COUNTED[name]
        ? rows.countLineHtml(`${num(list.total)}${most} ${COUNTED[name]}`, order && rows.toolHtml(order, "staff-sort", { iconName: "sort" })) : "";
      const above = (list.data.closed ? R.noteHtml(list.data.closed) : "") + (spec.above ? spec.above(list.data) : "");
      if (!list.items.length) return above + R.emptyHtml(filtered ? ["search", "gray"] : spec.icon, filtered ? spec.none : spec.empty);
      return above + `<div class="group">${line}${spec.rows(list.items)}</div>`
        + (list.has_more || list.status === "more" ? M.moreHtml("staff-more", name, spec.more, list.status === "more") : "");
    }

    function pickLabel(list, options, key) {
      const chosen = ((list.data && list.data[options]) || []).find((item) => item.id === (list.data[key] || ""));
      return chosen ? chosen.label : "";
    }

    /** The search (which keeps the keyboard while the rows under it change) and the rows. */
    function listHtml(name) {
      const list = listOf(name);
      if (!list.status) load(name);
      const filter = name === "customers" && list.data
        ? { label: pickLabel(list, "colors", "color") || pickLabel(list, "filters", "filter") || "همه", action: "staff-filter" } : null;
      const search = LISTS[name].search ? rows.searchHtml({ name, value: list.q, label: LISTS[name].search, filter }) : "";
      return search + `<div id="staff-list" class="svc-stack">${listBodyHtml(name)}</div>`;
    }

    function drawList(name) {
      const active = host.doc.activeElement;
      const typing = active && active.matches && active.matches("[data-input=staff-search]");
      const body = typing ? host.doc.getElementById("staff-list") : null;
      if (body) body.innerHTML = listBodyHtml(name);
      else host.render();
    }

    function currentList() {
      return host.state.view === "customers" ? PEOPLE_LISTS[desk.peopleTab] || "customers" : desk.moneyTab;
    }

    /* ---------- the two areas ---------- */

    function rights() {
      const ops = host.ops();
      return (ops && ops.rights) || {};
    }

    /** The panel's tabs, in its order. */
    function peopleTabs(ops) {
      return [
        rights().customers && { id: "users", label: "کاربران" },
        rights().resellers && { id: "resellers", label: "نمایندگان" },
        ops.has_children && { id: "children", label: "زیرمجموعه‌ها" },
        ops.can_tickets && { id: "support", label: "پشتیبانی", count: workOf(ops, "tickets") },
      ].filter(Boolean);
    }

    function workOf(ops, key) {
      const row = (ops.work || []).find((item) => item.key === key);
      return row ? Number(row.count) || 0 : 0;
    }

    /** Everything that waits in «مالی», as the panel counts it: the receipts and what is done in the web panel. */
    function moneyWork(ops) {
      return (ops.work || []).reduce((sum, row) => sum + (row.key === "tickets" ? 0 : Number(row.count) || 0), 0);
    }

    /** The open tab when this person has it, else their first one. */
    function openTab(tabs, wanted) {
      return tabs.some((tab) => tab.id === wanted) ? wanted : tabs.length ? tabs[0].id : "";
    }

    function tabsHtml(tabs, active, action, label) {
      return tabs.length > 1 ? rows.tabsHtml(tabs, active, action, label) : "";
    }

    /** ``supportHtml``: draws the ticket desk, which app.js owns. */
    function customersHtml(ops, supportHtml) {
      const tabs = peopleTabs(ops);
      desk.peopleTab = openTab(tabs, desk.peopleTab);
      if (!tabs.length) return R.emptyHtml("lock", "این بخش برای شما باز نیست.");
      return tabsHtml(tabs, desk.peopleTab, "customers-tab", "بخش‌های مشتری‌ها") + (desk.peopleTab === "support" ? supportHtml() : listHtml(PEOPLE_LISTS[desk.peopleTab]));
    }

    function moneyTabs(ops) {
      return [
        ops.can_review && { id: "waiting", label: "منتظر", count: moneyWork(ops) },
        rights().orders && { id: "orders", label: "سفارش‌ها" },
        rights().payments && { id: "payments", label: "پرداخت‌ها" },
        rights().report && { id: "report", label: "گزارش" },
      ].filter(Boolean);
    }

    /** ``othersHtml``: the waiting work that is done in the web panel. */
    function financeHtml(ops, othersHtml) {
      const tabs = moneyTabs(ops);
      desk.moneyTab = openTab(tabs, desk.moneyTab);
      if (!tabs.length) return R.emptyHtml("lock", "این بخش برای شما باز نیست.");
      const strip = tabsHtml(tabs, desk.moneyTab, "finance-tab", "بخش‌های مالی");
      if (desk.moneyTab === "report") return strip + reportHtml();
      return strip + listHtml(desk.moneyTab) + (desk.moneyTab === "waiting" ? othersHtml : "");
    }

    function openPeopleTab(tab) {
      if (tab !== "support" && !Object.prototype.hasOwnProperty.call(PEOPLE_LISTS, tab)) return;
      desk.peopleTab = tab;
      if (host.state.view === "customers") host.render();
      else host.go("customers");
    }

    function openMoneyTab(tab) {
      if (tab !== "report" && !(tab in LISTS && LISTS[tab].view === "finance")) return;
      desk.moneyTab = tab;
      if (host.state.view === "finance") host.render();
      else host.go("finance");
    }

    function reportHtml() {
      if (!desk.report) loadReport();
      const report = desk.report;
      const periods = rows.tabsHtml(M.PERIODS, desk.period, "staff-period", "بازهٔ زمانی");
      if (report.status === "error") return periods + R.errorHtml(report.error, "staff-list-retry");
      return periods + (report.data ? M.reportHtml(report.data) : R.loadingHtml(3));
    }

    async function loadReport() {
      const report = { status: "loading", data: desk.report && desk.report.data };
      desk.report = report;
      try {
        Object.assign(report, { status: "ready", data: await core.api(BASE + "report" + queryText({ period: desk.period })) });
      } catch (err) {
        Object.assign(report, { status: "error", error: err.message });
      }
      if (desk.report === report && host.state.view === "finance" && desk.moneyTab === "report") host.render();
    }

    function pickPeriod(id) {
      if (!M.PERIODS.some((p) => p.id === id)) return;
      desk.period = id;
      loadReport();
      host.render();
    }

    /* ---------- the filter and the order of the customers ---------- */

    function openFilter() {
      const { data } = listOf("customers");
      if (!data) return;
      openWindow("staff-filter", "فیلتر کاربران",
        rows.choicesHtml("", data.filters, data.color ? "" : data.filter, "staff-filter-pick")
          + rows.choicesHtml("برچسب", data.colors, data.color, "staff-color-pick"), { reopen: openFilter });
    }

    function openSort() {
      const name = currentList();
      const { data } = listOf(name);
      if (data && SORTED.has(name)) openWindow("staff-sort", name === "resellers" ? "ترتیب نمایندگان" : "ترتیب کاربران", rows.choicesHtml("", data.sorts, data.sort, "staff-sort-pick"), { reopen: openSort });
    }

    function pick(changes, name = "customers") {
      Object.assign(listOf(name).picks, changes);
      host.closeSheet();
      load(name);
    }

    /* ---------- windows ---------- */

    /**
     * ``reopen`` draws this same window again (after a change, or when the one opened from it is closed); ``back`` is
     * the ``reopen`` of the window it was opened from.
     */
    function openWindow(kind, title, html, { reopen, back } = {}) {
      return host.openSheet(kind, title, html, { reopen, back });
    }

    function opener() {
      return host.state.sheet ? host.state.sheet.reopen || null : null;
    }

    /** Leave a window whose work is done: to the one it was opened from, else close. */
    function finish(back) {
      if (back) back();
      else host.closeSheet();
    }

    /** Show what is known at once and what the server says when it lands. */
    async function openRecord({ kind, title, cache, id, path, html, reopen, back }) {
      const known = cache.get(id);
      const seq = openWindow(kind, title, known ? html(known) : R.loadingHtml(3), { reopen, back });
      try {
        const data = await core.api(BASE + path);
        cache.set(id, data);
        host.setSheetBody(seq, html(data));
      } catch (err) {
        cache.delete(id);
        host.setSheetBody(seq, R.errorHtml(err.message, "staff-reopen"));
      }
    }

    function openCustomer(id, back) {
      if (!id) return undefined;
      return openRecord({
        kind: "staff-customer", title: "اطلاعات کاربر", cache: desk.cards, id, path: "customers/" + id, html: P.customerHtml,
        reopen: () => openCustomer(id, back), back,
      });
    }

    function openService(id, back) {
      if (!id) return undefined;
      return openRecord({
        kind: "staff-service", title: "سرویس", cache: desk.services, id, path: "services/" + id, html: P.serviceHtml,
        reopen: () => openService(id, back), back,
      });
    }

    function openReseller(id, back) {
      if (!id) return undefined;
      return openRecord({
        kind: "staff-reseller", title: "نماینده", cache: desk.resellers, id, path: "resellers/" + id, html: O.resellerHtml,
        reopen: () => openReseller(id, back), back,
      });
    }

    async function openResellerUsage(id, back) {
      if (!id) return;
      const seq = openWindow("staff-reseller-usage", "گزارش مصرف", R.loadingHtml(3), { reopen: () => openResellerUsage(id, back), back });
      try {
        const report = await core.api(BASE + "resellers/" + id + "/usage");
        desk.usage = { id, back, report };
        host.setSheetBody(seq, R.usageReportHtml(report));
      } catch (err) {
        host.setSheetBody(seq, R.errorHtml(err.message, "staff-reopen"));
      }
    }

    /** One change on the report that is open; the report is read again afterwards. */
    async function changeUsage({ question, path, body, done, trigger }) {
      const { id, back } = desk.usage;
      if (!(await core.confirmAction(question))) return;
      await send({ path: `resellers/${id}/${path}`, body, keyed: false, trigger, done, leave: () => openResellerUsage(id, back) });
    }

    function forgiveUsage(trigger) {
      const owed = desk.usage && desk.usage.report.unbilled;
      if (!owed) return undefined;
      return changeUsage({ question: `${owed.text} بخشیده شود؟ این کار برگشت ندارد.`, path: "forgive",
        body: { start: owed.start, end: owed.end }, done: "بخشیده شد", trigger });
    }

    function removeCap(trigger) {
      if (!desk.usage) return undefined;
      return changeUsage({ question: "سقف مصرف این نماینده برداشته شود؟", path: "cap-off", done: "سقف برداشته شد", trigger });
    }

    async function openOrdersOf(id, back) {
      const card = desk.cards.get(id);
      const reopen = () => openOrdersOf(id, back);
      const seq = openWindow("staff-orders", card ? `سفارش‌های ${card.name}` : "سفارش‌ها", R.loadingHtml(3), { reopen, back });
      try {
        const data = await core.api(BASE + "orders" + queryText({ customer: id }));
        desk.theirOrders = data.items || [];
        host.setSheetBody(seq, data.items.length ? M.orderRowsHtml(data.items) : R.emptyHtml("receipt", "سفارشی پیدا نشد."));
      } catch (err) {
        host.setSheetBody(seq, R.errorHtml(err.message, "staff-reopen"));
      }
    }

    /** A record of one of the lists on the page, or of the window's own results. */
    function findRow(name, id) {
      const places = [listOf(name).items, (desk.found && desk.found[name]) || [], name === "orders" ? desk.theirOrders : []];
      return places.flat().find((item) => Number(item.id) === id) || null;
    }

    function openOrder(id, back) {
      const item = findRow("orders", id);
      if (item) openWindow("staff-order", `سفارش ${num(id)}`, M.orderHtml(item, rights().customers), { reopen: () => openOrder(id, back), back });
    }

    function openPayment(id, back) {
      const item = findRow("payments", id);
      if (item) openWindow("staff-payment", `پرداخت ${num(id)}`, M.paymentHtml(item, rights().customers), { reopen: () => openPayment(id, back), back });
    }

    /* ---------- the search of the header ---------- */

    function foundHtml() {
      const found = desk.found || {};
      if (!found.q) return "";
      if (found.status === "loading") return R.loadingHtml(3);
      if (found.status === "error") return R.errorHtml(found.error);
      const html = (found.customers.length ? rows.groupHtml("کاربران", P.customerRowsHtml(found.customers)) : "")
        + (found.orders.length ? rows.groupHtml("سفارش‌ها", M.orderRowsHtml(found.orders)) : "");
      return html || R.emptyHtml(["search", "gray"], "چیزی پیدا نشد.");
    }

    function openSearch() {
      desk.found = { q: "", ...(desk.found || {}), customers: (desk.found && desk.found.customers) || [], orders: (desk.found && desk.found.orders) || [] };
      openWindow("staff-search", "جست‌وجو", rows.searchHtml({ name: "all", value: desk.found.q, label: "نام، آیدی یا شمارهٔ سفارش" })
        + `<div id="staff-found" class="svc-stack">${foundHtml()}</div>`, { reopen: openSearch });
    }

    async function searchAll(q) {
      const found = { q, status: q ? "loading" : "", customers: [], orders: [] };
      desk.found = found;
      drawFound();
      if (!q) return;
      const read = (allowed, path) => (allowed ? core.api(BASE + path + queryText({ q })) : Promise.resolve({ items: [] }));
      try {
        const [customers, orders] = await Promise.all([read(rights().customers, "customers"), read(rights().orders, "orders")]);
        Object.assign(found, { status: "ready", customers: customers.items.slice(0, SEARCH_SHOWN), orders: orders.items.slice(0, SEARCH_SHOWN) });
      } catch (err) {
        Object.assign(found, { status: "error", error: err.message });
      }
      if (desk.found === found) drawFound();
    }

    function drawFound() {
      const place = host.state.sheet && host.state.sheet.kind === "staff-search" ? host.doc.getElementById("staff-found") : null;
      if (place) place.innerHTML = foundHtml();
    }

    function typeSearch(el) {
      const name = el.getAttribute("data-list");
      const q = String(el.value || "").trim().slice(0, 64);
      root.clearTimeout(searchTimer);
      searchTimer = root.setTimeout(() => {
        if (name === "all") {
          if (!desk.found || desk.found.q !== q) searchAll(q);
          return;
        }
        if (!Object.prototype.hasOwnProperty.call(LISTS, name) || listOf(name).q === q) return;
        listOf(name).q = q;
        load(name);
      }, SEARCH_DEBOUNCE_MS);
    }

    /* ---------- receipts ---------- */

    function dropImage() {
      if (desk.image && root.URL && root.URL.revokeObjectURL) root.URL.revokeObjectURL(desk.image);
      desk.image = null;
    }

    /** The window is gone: its photo and the search it held go with it. */
    function windowClosed() {
      dropImage();
      desk.found = null;
    }

    function reviewReasons() {
      const { data } = listOf("waiting");
      return (data && data.reasons) || [];
    }

    async function openReview(id) {
      const list = listOf("waiting");
      const found = findRow("waiting", id);
      if (!found) return;
      const item = rights().customers ? found : { ...found, customer_id: 0 };
      dropImage();
      const place = `رسید ${num(list.items.indexOf(found) + 1)} از ${num(Math.max(list.total, list.items.length))}`;
      const seq = openWindow("review", place, R.reviewSheetHtml(item, "", ""), { reopen: () => openReview(id) });
      if (item.has_photo === false) return;
      let url = "";
      let error = "";
      try {
        url = root.URL.createObjectURL(await core.api(`/api/mini/review/${id}/receipt`, { blob: true }));
      } catch (err) {
        error = err.message;
      }
      if (seq !== host.state.sheetSeq) {
        if (url) root.URL.revokeObjectURL(url);
        return;
      }
      desk.image = url || null;
      host.setSheetBody(seq, R.reviewSheetHtml(item, url, error));
    }

    function pickRejectReason(id, back) {
      if (!findRow("waiting", id)) return;
      openWindow("review-reject", "علت رد رسید", R.rejectReasonsHtml(id, reviewReasons()), { reopen: () => pickRejectReason(id, back), back });
    }

    function approveReview(id, trigger) {
      const confirm = "این پرداخت تأیید شود؟ مبلغ به حساب مشتری منظور یا سفارش تحویل داده می‌شود.";
      return decide({ kind: "approve", id, trigger, confirm, done: "پرداخت تأیید شد", body: {} });
    }

    function rejectReview(id, ref, trigger) {
      const reason = reviewReasons().find((r) => r.ref === ref);
      if (!reason) return undefined;
      const warning = reason.confirm ? " این دلیل در سابقهٔ مشتری می‌ماند." : "";
      return decide({ kind: "reject", id, trigger, confirm: `پرداخت با دلیل «${reason.title}» رد شود؟${warning}`, done: "پرداخت رد شد", body: { reason: ref } });
    }

    /** One request per tap and no automatic retry: the queue is read again either way. */
    async function decide({ kind, id, trigger, confirm, done, body }) {
      if (!findRow("waiting", id) || !(await core.confirmAction(confirm))) return;
      await host.guarded("review:" + id, trigger, async () => {
        const seq = host.state.sheetSeq;
        try {
          const res = await core.api(`/api/mini/review/${id}/${kind}`, { method: "POST", body });
          core.haptic("ok");
          core.toast(res.message || done);
        } catch (err) {
          core.toast(err.status === 0 ? "نتیجه مشخص نشد؛ فهرست رسیدها دوباره خوانده شد." : err.message, "err");
          if (err.code === "stale_launch") return;
        }
        if (seq === host.state.sheetSeq) host.closeSheet();
        changed("waiting", "orders", "payments");
      });
    }

    /* ---------- changes ---------- */

    function keyFor(path, body) {
      const content = JSON.stringify(body);
      const waiting = unanswered.get(path);
      return waiting && waiting.content === content ? waiting : { content, key: core.newRequestKey() };
    }

    /** The lists that show what was changed are read again; the bell and the tabs count anew. */
    function changed(...names) {
      names.forEach(forget);
      desk.report = null;
      store.forget();
      host.changed();
    }

    /**
     * Send one change. A lost answer keeps the window open with the same key, so pressing again is safe; anything else
     * the server says is final. ``after`` runs with the answer, ``leave`` moves on only from the window it was sent from.
     */
    async function send({ path, body = {}, keyed = true, trigger, done, about, after, leave }) {
      await host.guarded("staff:" + path, trigger, async () => {
        const ask = keyFor(path, body);
        const seq = host.state.sheetSeq;
        let res;
        try {
          res = await core.api(BASE + path, { method: "POST", body: keyed ? { ...body, key: ask.key } : body });
        } catch (err) {
          if (err.code === "unknown_outcome") {
            // The panel never answered the server: the record of the person is read again before anyone repeats it.
            unanswered.delete(path);
            core.toast(err.message, "err");
            changed("customers");
            if (seq === host.state.sheetSeq) finish(host.state.sheet && host.state.sheet.back);
            return;
          }
          const isLost = WAIT_STATUSES.has(err.status);
          if (isLost) unanswered.set(path, ask);
          else unanswered.delete(path);
          core.toast(isLost && keyed ? UNKNOWN_OUTCOME : isLost ? "نتیجه مشخص نشد؛ پیش از تلاش دوباره وضعیت را ببینید." : err.message, "err");
          return;
        }
        unanswered.delete(path);
        core.haptic("ok");
        core.toast(res && res.changed === false ? ALREADY_SENT : (res && res.message) || done, "ok", about);
        if (after) after(res);
        if (seq === host.state.sheetSeq) leave(res);
      });
    }

    /** ``modes``: the two ways of a form that is not an increase or a decrease; ``draft`` starts it filled in. */
    function openForm(form, draw) {
      desk.form = { draft: { mode: "credit" }, ...form, draw };
      draw();
    }

    function openPurse(kind, id, back) {
      const card = desk.cards.get(id);
      if (!card) return;
      const draw = () => openWindow("staff-purse", `${kind === "wallet" ? "کیف پول" : "امتیاز"} ${card.name}`,
        P.purseHtml(kind, card[kind], desk.form.draft), { reopen: draw, back });
      openForm({ kind, id, back, balance: card[kind] }, draw);
    }

    function submitPurse(form, trigger) {
      const { kind, id, back, balance, draft } = desk.form;
      const amount = core.parseAmount(draft.amount);
      if (!amount) return core.toast(kind === "wallet" ? "مبلغ را وارد کنید" : "امتیاز را وارد کنید", "err");
      if (P.balanceAfter(balance, draft) === null) return core.toast("موجودی برای این کاهش کافی نیست", "err");
      if (!hasReason(draft)) return undefined;
      return send({
        path: `customers/${id}/${kind}`, body: { amount: String(amount), mode: draft.mode, reason: draft.reason }, trigger,
        done: draft.mode === "debit" ? "کاهش ثبت شد" : "افزایش ثبت شد", leave: () => finish(back),
      });
    }

    function hasReason(draft) {
      if (String(draft.reason || "").trim().length >= 3) return true;
      core.toast("علت را بنویسید (دست‌کم ۳ حرف)", "err");
      return false;
    }

    // The windows that only need a reason: what they say, where they are sent and what is read again.
    const REASONED = {
      block: { title: "مسدود کردن کاربر", icon: "ban", path: (id) => `customers/${id}/block`, done: "کاربر مسدود شد",
        text: "این کاربر دیگر نمی‌تواند از ربات استفاده کند. سرویس‌هایش خاموش نمی‌شوند." },
      disable: { title: "غیرفعال کردن کاربر", icon: "power", path: (id) => `customers/${id}/hold`, done: "حساب غیرفعال شد",
        text: "همهٔ سرویس‌های این کاربر خاموش می‌شوند و زمان و حجمشان حفظ می‌شود تا دوباره فعال شود." },
      "service-off": { title: "خاموش کردن سرویس", icon: "power", path: (id) => `services/${id}/switch`, done: "سرویس خاموش شد", on: false,
        text: "اتصال این سرویس قطع می‌شود. زمان و حجم باقی‌مانده حفظ می‌شود تا دوباره روشن شود." },
    };

    function openReasoned(name, id, back) {
      const spec = REASONED[name];
      const draw = () => openWindow("staff-reason", spec.title,
        P.reasonWindowHtml({ text: spec.text, label: spec.title, iconName: spec.icon, draft: desk.form.draft }), { reopen: draw, back });
      openForm({ kind: name, id, back }, draw);
    }

    function submitReasoned(form, trigger) {
      const { kind, id, back, draft } = desk.form;
      const spec = REASONED[kind];
      if (!hasReason(draft)) return undefined;
      return send({
        path: spec.path(id), body: { on: spec.on !== false, reason: draft.reason }, keyed: false, trigger, done: spec.done, after: () => changed("customers"), leave: () => finish(back),
      });
    }

    /** Opening again what was shut needs no reason, only a yes. */
    async function release(path, confirm, done, back, trigger) {
      if (!(await core.confirmAction(confirm))) return;
      await send({ path, body: { on: path.endsWith("/switch"), reason: "" }, keyed: false, trigger, done, after: () => changed("customers"), leave: () => finish(back) });
    }

    function openMessage(id, back) {
      const card = desk.cards.get(id);
      const draw = () => openWindow("staff-message", card ? `پیام به ${card.name}` : "پیام", P.messageHtml(desk.form.draft), { reopen: draw, back });
      openForm({ id, back }, draw);
    }

    function submitMessage(form, trigger) {
      const { id, back, draft } = desk.form;
      const text = String(draft.text || "").trim();
      if (!text) return core.toast("متن پیام را بنویسید", "err");
      return send({ path: `customers/${id}/message`, body: { text }, trigger, done: "پیام فرستاده شد", leave: () => finish(back) });
    }

    function openNewCustomer() {
      const draw = () => openWindow("staff-new-customer", "کاربر جدید", P.newCustomerHtml(desk.form.draft), { reopen: draw });
      openForm({}, draw);
    }

    function submitNewCustomer(form, trigger) {
      const { draft } = desk.form;
      const id = core.parseAmount(draft.telegram_id);
      if (!id) return core.toast("آیدی عددی تلگرام را وارد کنید", "err");
      return send({
        path: "customers", body: { telegram_id: String(id), full_name: draft.full_name || "", username: draft.username || "" }, keyed: false, trigger,
        done: "کاربر ساخته شد", after: () => changed("customers"), leave: (res) => openCustomer(Number(res.id) || 0, null),
      });
    }

    async function openAssign(id, back) {
      const card = desk.cards.get(id);
      const reopen = () => openAssign(id, back);
      const seq = openWindow("staff-assign", card ? `سرویس برای ${card.name}` : "سرویس جدید", R.loadingHtml(3), { reopen, back });
      try {
        const data = await core.api(BASE + "assignable-plans");
        desk.form = { id, back, plans: data.items || [] };
        host.setSheetBody(seq, desk.form.plans.length ? P.assignHtml(desk.form.plans) : R.emptyHtml("plans", "پلن فعالی برای ساخت سرویس نیست."));
      } catch (err) {
        host.setSheetBody(seq, R.errorHtml(err.message, "staff-reopen"));
      }
    }

    async function assignPlan(planId, trigger) {
      const { id, back, plans } = desk.form || {};
      const plan = (plans || []).find((item) => Number(item.id) === planId);
      if (!plan || !(await core.confirmAction(`سرویس «${plan.name}» بدون دریافت پول برای این کاربر ساخته شود؟`))) return;
      await send({ path: `customers/${id}/services`, body: { plan_id: planId }, trigger, done: "سرویس ساخته شد", after: () => changed("customers"), leave: () => finish(back) });
    }

    function openRenew(id, back) {
      const service = desk.services.get(id);
      if (!service) return;
      const draw = () => openWindow("staff-renew", "تمدید سرویس", P.renewHtml(service, desk.form.draft), { reopen: draw, back });
      openForm({ id, back }, draw);
    }

    function submitRenew(form, trigger) {
      const { id, back, draft } = desk.form;
      if (!hasReason(draft)) return undefined;
      const service = desk.services.get(id);
      return send({ path: `services/${id}/renew`, body: { reason: draft.reason }, trigger, done: "سرویس تمدید شد", about: service && service.username, after: () => changed("customers"), leave: () => finish(back) });
    }

    /** The plans of one service, read anew every time so the prices are today's. */
    async function openPlans(id, back) {
      const reopen = () => openPlans(id, back);
      const seq = openWindow("staff-moves", "تغییر پلن", R.loadingHtml(3), { reopen, back });
      desk.plans = null;
      try {
        const data = await core.api(BASE + `services/${id}/plans`);
        desk.plans = { id, back, ...data };
        host.setSheetBody(seq, P.planListHtml(data, id, Boolean((host.ops() || {}).panel_base)));
      } catch (err) {
        host.setSheetBody(seq, R.errorHtml(err.message, "staff-reopen"));
      }
    }

    function chosenPlan(id, planId) {
      return (desk.plans && desk.plans.id === id && desk.plans.plans.find((one) => one.id === planId)) || null;
    }

    function pickPlan(id, planId) {
      const plan = chosenPlan(id, planId);
      if (plan) host.setSheetBody(host.state.sheetSeq, P.planWaysHtml(plan, id));
    }

    function openPlanPay(id, planId, wayName) {
      const plan = chosenPlan(id, planId);
      const way = plan && plan.ways.find((one) => one.way === wayName);
      if (!way) return;
      const { back, wallet } = desk.plans;
      const draw = () => openWindow("staff-move", "تغییر پلن", P.planPayHtml(desk.form), { reopen: draw, back: () => openPlans(id, back) });
      openForm({ id, back, plan, way, wallet, modes: way.payments, draft: { mode: way.payments[0] } }, draw);
    }

    function submitPlan(form, trigger) {
      const { id, back, plan, way, draft } = desk.form;
      if (!hasReason(draft)) return undefined;
      return send({
        path: `services/${id}/plan`, trigger, done: "پلن عوض شد", after: () => changed("customers"), leave: () => finish(back),
        body: { plan_id: plan.id, way: way.way, payment: draft.mode, amount: way.amount, reason: draft.reason },
      });
    }

    function openLeft(id, back) {
      const draw = () => openWindow("staff-left", "حجم و زمان", P.leftHtml(desk.form.draft), { reopen: draw, back });
      openForm({ id, back }, draw);
    }

    function submitLeft(form, trigger) {
      const { id, back, draft } = desk.form;
      const { days = "", gigabytes = "" } = draft;
      if (!days.trim() && !gigabytes.trim()) return core.toast("روز یا گیگ را وارد کنید", "err");
      if (!hasReason(draft)) return undefined;
      return send({
        path: `services/${id}/left`, body: { mode: draft.mode, days, gigabytes, reason: draft.reason }, trigger,
        done: draft.mode === "debit" ? "کاهش ثبت شد" : "افزایش ثبت شد", after: () => changed("customers"), leave: () => finish(back),
      });
    }

    function openVoid(id, back) {
      const item = findRow("payments", id);
      if (!item) return;
      const draw = () => openWindow("staff-void", "ابطال پرداخت", M.voidHtml(item, desk.form.draft), { reopen: draw, back });
      openForm({ id, back }, draw);
    }

    function submitVoid(form, trigger) {
      const { id, draft } = desk.form;
      if (!hasReason(draft)) return undefined;
      return sendVoid(id, { reason: draft.reason, refund: !!draft.refund, fake: !!draft.fake }, trigger);
    }

    /** The void itself is safe to send twice: the second one reports or finishes the first. */
    function sendVoid(id, body, trigger) {
      return send({
        path: `payments/${id}/void`, body, keyed: false, trigger, done: "پرداخت باطل شد", after: () => changed("payments", "orders", "customers"),
        leave: () => host.closeSheet(),
      });
    }

    async function resumeVoid(id, trigger) {
      const item = findRow("payments", id);
      if (!item || !item.open_void || !(await core.confirmAction("ابطال ناتمام این پرداخت ادامه پیدا کند؟"))) return;
      await sendVoid(id, { reason: item.open_void.reason, refund: item.open_void.refund, fake: false }, trigger);
    }

    /** Keep what is typed, so switching increase and decrease (which draws the window again) loses nothing. */
    function typeForm(el) {
      if (!desk.form || !desk.form.draft || !el.name) return;
      desk.form.draft[el.name] = el.type === "checkbox" ? !!el.checked : String(el.value || "");
      const place = el.name === "amount" ? host.doc.getElementById("staff-after") : null;
      if (place) place.innerHTML = P.afterHtml(desk.form.kind, desk.form.balance, desk.form.draft);
    }

    function switchMode(mode) {
      if (!desk.form || !(desk.form.modes || ["credit", "debit"]).includes(mode) || desk.form.draft.mode === mode) return;
      desk.form.draft.mode = mode;
      desk.form.draw();
    }

    const kit = { host, send, openForm, openWindow, finish, opener, changed, form: () => desk.form };
    const children = root.PGMini.createChildrenDesk(kit);
    const childPlans = root.PGMini.createChildPlansDesk(kit);
    const childRequests = root.PGMini.createChildRequestsDesk(kit);
    const store = root.PGMini.createStoreDesk({
      ...kit,
      webPageHtml: (id) => root.PGMini.staff.webPageHtml(host.ops(), id),
    });

    const shortcuts = root.PGMini.createShortcutsDesk(kit);

    /* ---------- what app.js routes here ---------- */

    const idOf = (el) => {
      const n = Number(el.getAttribute("data-id"));
      return Number.isInteger(n) && n > 0 ? n : 0;
    };
    const pickOf = (el) => String(el.getAttribute("data-id") || "");

    const actions = {
      "customers-tab": (el) => openPeopleTab(el.getAttribute("data-tab")),
      "finance-tab": (el) => openMoneyTab(el.getAttribute("data-tab")),
      "staff-search": () => openSearch(),
      "staff-more": (el) => load(el.getAttribute("data-list") in LISTS ? el.getAttribute("data-list") : currentList(), { more: true }),
      "staff-list-retry": () => retry(),
      "staff-reopen": () => host.state.sheet && host.state.sheet.reopen && host.state.sheet.reopen(),
      "staff-filter": () => openFilter(),
      "staff-filter-pick": (el) => pick({ only: pickOf(el), color: "" }),
      "staff-color-pick": (el) => pick({ only: "", color: pickOf(el) }),
      "staff-sort": () => openSort(),
      "staff-sort-pick": (el) => pick({ sort: pickOf(el) }, currentList()),
      "staff-period": (el) => pickPeriod(el.getAttribute("data-tab")),
      "staff-customer": (el) => openCustomer(idOf(el), opener()),
      "staff-customer-new": () => openNewCustomer(),
      "staff-orders-of": (el) => openOrdersOf(idOf(el), opener()),
      "staff-order": (el) => openOrder(idOf(el), opener()),
      "staff-payment": (el) => openPayment(idOf(el), opener()),
      "staff-service": (el) => openService(idOf(el), opener()),
      "staff-wallet": (el) => openPurse("wallet", idOf(el), opener()),
      "staff-points": (el) => openPurse("points", idOf(el), opener()),
      "staff-mode": (el) => switchMode(el.getAttribute("data-tab")),
      "staff-message": (el) => openMessage(idOf(el), opener()),
      "staff-assign": (el) => openAssign(idOf(el), opener()),
      "staff-assign-plan": (el) => assignPlan(idOf(el), el),
      "staff-block": (el) => openReasoned("block", idOf(el), opener()),
      "staff-disable": (el) => openReasoned("disable", idOf(el), opener()),
      "staff-unblock": (el) => release(`customers/${idOf(el)}/block`, "این کاربر دوباره بتواند از ربات استفاده کند؟", "مسدودی برداشته شد", opener(), el),
      "staff-enable": (el) => release(`customers/${idOf(el)}/hold`, "حساب و سرویس‌های این کاربر دوباره فعال شوند؟", "حساب فعال شد", opener(), el),
      "staff-service-off": (el) => openReasoned("service-off", idOf(el), opener()),
      "staff-service-on": (el) => release(`services/${idOf(el)}/switch`, "این سرویس دوباره روشن شود؟", "سرویس روشن شد", opener(), el),
      "staff-renew": (el) => openRenew(idOf(el), opener()),
      "staff-left": (el) => openLeft(idOf(el), opener()),
      "staff-moves": (el) => openPlans(idOf(el), desk.plans && desk.plans.id === idOf(el) && host.state.sheet && host.state.sheet.kind === "staff-moves" ? desk.plans.back : opener()),
      "staff-move-pick": (el) => pickPlan(idOf(el), Number(el.getAttribute("data-plan"))),
      "staff-move-way": (el) => openPlanPay(idOf(el), Number(el.getAttribute("data-plan")), el.getAttribute("data-way")),
      "staff-void": (el) => openVoid(idOf(el), opener()),
      "staff-void-resume": (el) => resumeVoid(idOf(el), el),
      "open-review": (el) => openReview(idOf(el)),
      "review-approve": (el) => approveReview(idOf(el), el),
      "review-reject": (el) => pickRejectReason(idOf(el), opener()),
      "review-reject-with": (el) => rejectReview(idOf(el), el.getAttribute("data-ref"), el),
      "staff-reseller": (el) => openReseller(idOf(el), opener()),
      "staff-reseller-usage": (el) => openResellerUsage(idOf(el), opener()),
      "staff-forgive": (el) => forgiveUsage(el),
      "staff-cap-off": (el) => removeCap(el),
      ...children.actions,
      ...childPlans.actions,
      ...childRequests.actions,
      ...store.actions,
      ...shortcuts.actions,
    };

    const withButton = (submit) => (form) => submit(form, form.querySelector("button[type=submit]"));
    const forms = {
      "staff-purse": withButton(submitPurse), "staff-reason": withButton(submitReasoned), "staff-message": withButton(submitMessage),
      "staff-new-customer": withButton(submitNewCustomer), "staff-renew": withButton(submitRenew), "staff-left": withButton(submitLeft), "staff-move": withButton(submitPlan), "staff-void": withButton(submitVoid),
      ...Object.fromEntries(Object.entries({ ...store.forms, ...children.forms, ...childPlans.forms, ...childRequests.forms }).map(([name, submit]) => [name, withButton(submit)])),
    };

    const inputs = { "staff-search": typeSearch, "staff-form": typeForm };

    function retry() {
      if (host.state.view === "finance" && desk.moneyTab === "report") desk.report = null;
      else if (host.state.view !== "customers" && host.state.view !== "finance") store.forget();
      else forget(currentList());
      host.render();
    }

    /** Everything is read again on the next drawing (a pull to refresh, or a new visit to an area). */
    function reset() {
      Object.keys(desk.lists).forEach(forget);
      desk.report = null;
      desk.cards.clear();
      desk.services.clear();
      desk.resellers.clear();
      children.forget();
      store.forget();
    }

    /** The list of tickets is the open part of «مشتری‌ها», so the way back from a ticket leads to it. */
    function showSupport() {
      desk.peopleTab = "support";
    }

    /** The round buttons of an area's header: the search of the whole shop, and «+» where a person can be added. */
    function searchButtonHtml() {
      return rights().customers || rights().orders ? R.headButtonHtml("search", "جست‌وجو", "staff-search") : "";
    }

    function addButtonHtml() {
      if (desk.peopleTab === "children") {
        const { data } = listOf("children");
        return data && !data.closed ? R.headButtonHtml("plus", "زیرمجموعهٔ جدید", "staff-child-new") : "";
      }
      return rights().customers && desk.peopleTab === "users" ? R.headButtonHtml("plus", "کاربر جدید", "staff-customer-new") : "";
    }

    return Object.freeze({ actions, forms, inputs, files: store.files, customersHtml, financeHtml, searchButtonHtml, addButtonHtml, retry, reset, showSupport, windowClosed,
      storeHtml: store.storeHtml, settingsHtml: store.settingsHtml, storePageHtml: store.pageHtml, storeAddHtml: store.addButtonHtml });
  }

  root.PGMini.createStaffDesk = createDesk;
})(typeof window === "object" ? window : globalThis);
