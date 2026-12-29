/* The window that chooses the shortcuts of the staff's home, as the web panel's own (home-shortcuts.js): a row is its
   square, its name, arrows while it is on, and the switch. A switch or an arrow is saved at once; the rows that are on
   stand first, in the order of the home. A change that was not saved goes back. */
(function (root) {
  "use strict";

  const { core, render: R, rows, staff } = root.PGMini;
  const { esc, num } = core;

  const URL = "/api/mini/staff/shortcuts";
  const TITLE = "میان‌برها";

  /* ---------- markup ---------- */

  function moveHtml(item, step, isOff) {
    const up = step < 0;
    return `<button type="button" class="icon-btn" data-action="staff-shortcut-move" data-id="${esc(item.id)}" data-step="${step}"${isOff ? " disabled" : ""} aria-label="${esc(`«${item.label}» ${up ? "بالاتر" : "پایین‌تر"}`)}">${rows.icon(up ? "up" : "down", 20)}</button>`;
  }

  /** ``at``: its place among the rows that are on, -1 when it is off. */
  function rowHtml(item, at, count, isFull) {
    const on = at !== -1;
    const name = `shortcut-${item.id}`;
    const moves = on ? `<span class="shortcut-moves">${moveHtml(item, -1, at === 0)}${moveHtml(item, 1, at === count - 1)}</span>` : "";
    return `<div class="list-row has-tile switch-row shortcut-row" data-shortcut="${esc(item.id)}">${rows.tileHtml(staff.shortcutTile(item.id))}
      <span class="row-text"><span class="row-title" id="${esc(name)}">${esc(item.label)}</span></span>${moves}
      ${rows.switchHtml({ on, action: "staff-shortcut-pick", attrs: { id: item.id }, labelledby: name, disabled: !on && isFull })}</div>`;
  }

  /** ``items`` in their own places; ``keys``: what is on, in its order; ``shipped``: what is on before any choice. */
  function shortcutsWindowHtml({ items, keys, shipped, limit, problem }) {
    const chosen = keys.map((key) => items.find((item) => item.id === key));
    const others = items.filter((item) => !keys.includes(item.id));
    const list = [...chosen, ...others].map((item, i) => rowHtml(item, i < keys.length ? i : -1, keys.length, keys.length >= limit));
    return `${problem ? R.noteHtml(problem) : ""}
      <p class="lead">${esc(`تا ${num(limit)} میان‌بر، فقط برای خودتان. روشن‌ها بالا می‌آیند و هر تغییر همان لحظه ذخیره می‌شود.`)}</p>
      ${rows.listHtml("", list, TITLE)}
      <button type="button" class="btn ghost block" data-action="staff-shortcut-default"${keys.join() === shipped.join() ? " disabled" : ""}>${R.icon("refresh", 18)}پیش‌فرض</button>`;
  }

  /* ---------- the window ---------- */

  /** ``kit``: { host, openWindow, changed } of the desk. */
  function createShortcutsDesk({ host, openWindow, changed }) {
    // The choice that is open: { seq, items, keys, shipped, saved, unseen, limit, problem, asked, turn }.
    let choice = null;

    const isOpen = (c) => !!c && c === choice && c.seq === host.state.sheetSeq;

    async function open() {
      const seq = openWindow("staff-shortcuts", TITLE, R.loadingHtml(4), { reopen: open });
      let found;
      try {
        found = await core.api(URL);
      } catch (err) {
        host.setSheetBody(seq, R.errorHtml(err.message, "staff-reopen"));
        return;
      }
      if (seq !== host.state.sheetSeq) return;
      const hasPanel = !!(host.ops() || {}).panel_base;
      const isShown = (item) => hasPanel || !item.path;
      const byPlace = [...found.chosen, ...found.others].filter(isShown).sort((a, b) => a.place - b.place);
      const keys = found.chosen.filter(isShown).map((item) => item.id);
      choice = {
        seq, items: byPlace, keys, saved: keys, shipped: found.default_keys.filter((key) => byPlace.some((item) => item.id === key)), limit: found.limit, problem: "", asked: 0, turn: Promise.resolve(),
        // Chosen, but without a panel address there is nothing to open: kept as long as there is room.
        unseen: found.chosen.filter((item) => !isShown(item)).map((item) => item.id),
      };
      host.setSheetBody(seq, shortcutsWindowHtml(choice));
    }

    const rowNodes = () => Array.from(host.doc.querySelectorAll("[data-shortcut]"));
    const nodeOf = (key) => rowNodes().find((node) => node.dataset.shortcut === key);

    /** Draw the choice; each row that moved slides there, and ``turned``'s switch moves from where it was. */
    function draw(turned) {
      const from = new Map(rowNodes().map((node) => [node.dataset.shortcut, node.getBoundingClientRect().top]));
      host.setSheetBody(choice.seq, shortcutsWindowHtml(choice));
      const moved = rowNodes().filter((node) => from.has(node.dataset.shortcut));
      if (!moved.length) return;
      const away = moved.map((node) => from.get(node.dataset.shortcut) - node.getBoundingClientRect().top);
      moved.forEach((node, i) => {
        node.style.transition = "none";
        node.style.transform = away[i] ? `translateY(${away[i]}px)` : "";
      });
      const row = turned && nodeOf(turned);
      const knob = row && row.querySelector("[role=switch]");
      const isOn = knob && knob.getAttribute("aria-checked") === "true";
      if (knob) knob.setAttribute("aria-checked", String(!isOn));
      void moved[0].offsetHeight;
      if (knob) knob.setAttribute("aria-checked", String(isOn));
      moved.forEach((node) => { node.style.transition = node.style.transform = ""; });
    }

    /** One request at a time, so the last change is also the last one stored. */
    function save() {
      const c = choice;
      const keys = c.keys;
      const mine = c.asked += 1;
      c.turn = c.turn.then(() => core.api(URL, { method: "POST", body: { keys: [...keys, ...c.unseen].slice(0, c.limit) } })).then(() => {
        c.saved = keys;
        // The home behind the window is read again once, after the last change.
        if (mine === c.asked) changed();
      }).catch((err) => {
        // A later change is already on its way and answers for the list.
        if (mine !== c.asked) return;
        Object.assign(c, { keys: c.saved, problem: err.message });
        if (!isOpen(c)) {
          core.toast(err.message, "err");
          return;
        }
        draw();
        const note = host.doc.querySelector("#sheet-body .note");
        if (note) note.scrollIntoView({ block: "nearest" });
      });
      return c.turn;
    }

    function change(keys, turned) {
      Object.assign(choice, { keys, problem: "" });
      core.haptic("select");
      draw(turned);
      return save();
    }

    function pick(key) {
      if (!isOpen(choice) || !choice.items.some((item) => item.id === key)) return undefined;
      const { keys, limit } = choice;
      const on = keys.includes(key);
      if (!on && keys.length >= limit) return undefined;
      const saved = change(on ? keys.filter((k) => k !== key) : [...keys, key], key);
      // The rows were drawn again, which drops the focus.
      const row = nodeOf(key);
      if (row) row.querySelector("[role=switch]").focus({ preventScroll: true });
      return saved;
    }

    function move(key, step) {
      if (!isOpen(choice)) return undefined;
      const keys = choice.keys.slice();
      const at = keys.indexOf(key);
      const to = at + step;
      if (at === -1 || Math.abs(step) !== 1 || to < 0 || to >= keys.length) return undefined;
      [keys[at], keys[to]] = [keys[to], keys[at]];
      const saved = change(keys);
      const row = nodeOf(key);
      if (row) {
        // At the end of the list the pressed arrow is off.
        (row.querySelector(`[data-step="${step}"]:not(:disabled)`) || row.querySelector("[data-step]:not(:disabled)")).focus({ preventScroll: true });
        row.scrollIntoView({ block: "nearest" });
      }
      return saved;
    }

    function putDefault() {
      return isOpen(choice) && choice.keys.join() !== choice.shipped.join() ? change(choice.shipped) : undefined;
    }

    const keyOf = (el) => String(el.getAttribute("data-id") || "");
    const actions = {
      "staff-shortcuts": () => open(),
      "staff-shortcut-default": () => putDefault(),
      "staff-shortcut-pick": (el) => pick(keyOf(el)),
      "staff-shortcut-move": (el) => move(keyOf(el), Number(el.getAttribute("data-step"))),
    };
    return Object.freeze({ actions });
  }

  root.PGMini.createShortcutsDesk = createShortcutsDesk;
})(typeof window === "object" ? window : globalThis);
