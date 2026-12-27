/* Panel design language behaviors. Every control drives a real form field, so the
   server sees exactly the fields it saw before; this file only changes how they are picked. */
(function (root) {
  "use strict";

  function qs(scope, sel) {
    return sel ? scope.querySelector(sel) || document.querySelector(sel) : null;
  }

  /* ---------- Choice groups: [data-ds-choice] buttons with data-value -> target field ---------- */
  function choiceTarget(group) {
    return qs(group, group.getAttribute("data-ds-target"));
  }

  function syncChoice(group) {
    const target = choiceTarget(group);
    if (!target) return;
    const value = String(target.value == null ? "" : target.value);
    const disabled = new Set();
    if (target.tagName === "SELECT") {
      Array.from(target.options).forEach((o) => { if (o.disabled) disabled.add(o.value); });
    }
    let matched = false;
    group.querySelectorAll("[data-value]").forEach((btn) => {
      const also = (btn.getAttribute("data-ds-also") || "").split(",").filter(Boolean);
      const on = btn.getAttribute("data-value") === value || also.indexOf(value) >= 0;
      if (on) matched = true;
      btn.classList.toggle("on", on);
      btn.setAttribute("aria-checked", on ? "true" : "false");
      btn.disabled = disabled.has(btn.getAttribute("data-value"));
    });
    const other = group.querySelector("[data-ds-other]");
    if (other) {
      const on = !matched;
      other.classList.toggle("on", on);
      other.setAttribute("aria-checked", on ? "true" : "false");
    }
    const otherField = qs(group, group.getAttribute("data-ds-other-field"));
    if (otherField) otherField.hidden = matched;
  }

  /** Typing in the box of the group's own «other»: on the way to 300 the value is 30, which is a chip, so the box
      waits for the end of the typing (the change event) before it closes. */
  function isTypingOther(group, target, eventType) {
    const otherField = qs(group, group.getAttribute("data-ds-other-field"));
    return eventType === "input" && Boolean(otherField) && !otherField.hidden && otherField.contains(target);
  }

  function pickChoice(group, btn) {
    const target = choiceTarget(group);
    if (!target || btn.disabled) return;
    if (btn.hasAttribute("data-ds-other")) {
      const otherField = qs(group, group.getAttribute("data-ds-other-field"));
      group.querySelectorAll("[data-value]").forEach((b) => { b.classList.remove("on"); b.setAttribute("aria-checked", "false"); });
      btn.classList.add("on");
      btn.setAttribute("aria-checked", "true");
      if (otherField) {
        const opens = otherField.hidden;
        otherField.hidden = false;
        const input = otherField.querySelector("input") || target;
        // The number of the chip that was on is not the answer: the box opens empty.
        if (opens && input === target) {
          target.value = "";
          target.dispatchEvent(new Event("input", { bubbles: true }));
        }
        if (input && input.focus) input.focus();
      }
      return;
    }
    target.value = btn.getAttribute("data-value");
    target.dispatchEvent(new Event("input", { bubbles: true }));
    target.dispatchEvent(new Event("change", { bubbles: true }));
    syncChoice(group);
  }

  /* ---------- «نامحدود» toggles: [data-ds-unlimited] for a number field where 0 means no limit ---------- */
  function unlimitedField(btn) {
    return qs(btn.closest(".form-field") || document, btn.getAttribute("data-ds-unlimited"));
  }

  // data-ds-unlimited-hide="#field": a field that only means something while there is a limit, such as the time of
  // day next to an expiry date, is hidden while «نامحدود» is on.
  function setUnlimitedPressed(btn, on) {
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    const selector = btn.getAttribute("data-ds-unlimited-hide");
    const dependent = selector ? qs(document, selector) : null;
    if (!dependent || dependent.hidden === on) return;
    dependent.hidden = on;
    const grid = dependent.closest ? dependent.closest(PAIR_GRIDS) : null;
    if (grid) syncPairs(grid);
  }

  function syncUnlimited(btn) {
    const input = unlimitedField(btn);
    if (!input) return;
    const raw = String(input.value).trim();
    const on = btn.hasAttribute("data-ds-empty-is-unlimited") ? raw === "" : raw === "0";
    setUnlimitedPressed(btn, on);
    // Never locked: a field reading «نامحدود» still takes a typed number (see unlockUnlimited).
    input.readOnly = false;
    const wrap = input.closest(".ds-unit");
    if (wrap) wrap.classList.toggle("is-unlimited", on);
  }

  function toggleUnlimited(btn) {
    const input = unlimitedField(btn);
    if (!input) return;
    const on = btn.getAttribute("aria-pressed") !== "true";
    const emptyIsUnlimited = btn.hasAttribute("data-ds-empty-is-unlimited");
    if (on) {
      if (String(input.value).trim() !== "" && String(input.value).trim() !== "0") input.dataset.dsLast = input.value;
      input.value = emptyIsUnlimited ? "" : "0";
    } else {
      // An empty field would read as «نامحدود» again, so switching it off always leaves a number.
      input.value = input.dataset.dsLast || btn.getAttribute("data-ds-default") || (emptyIsUnlimited ? "1" : "");
    }
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    syncUnlimited(btn);
    if (!on) input.focus();
  }

  function unlimitedToggleFor(input) {
    const field = input && input.closest ? input.closest(".form-field") : null;
    if (!field) return null;
    return Array.from(field.querySelectorAll("[data-ds-unlimited]")).find((btn) => unlimitedField(btn) === input) || null;
  }

  function isUnlimitedValue(btn, value) {
    const raw = String(value).trim();
    return btn.hasAttribute("data-ds-empty-is-unlimited") ? raw === "" : raw === "" || raw === "0";
  }

  // Focusing a field that reads «نامحدود» opens it for a number, so the toggle never has to be pressed first.
  function unlockUnlimited(input) {
    const btn = unlimitedToggleFor(input);
    if (!btn || btn.getAttribute("aria-pressed") !== "true") return;
    if (!btn.hasAttribute("data-ds-empty-is-unlimited")) input.value = "";
    const wrap = input.closest(".ds-unit");
    if (wrap) wrap.classList.toggle("is-unlimited", false);
  }

  // Any number typed into the field applies and switches «نامحدود» off.
  function editUnlimited(input) {
    const btn = unlimitedToggleFor(input);
    if (!btn) return;
    setUnlimitedPressed(btn, isUnlimitedValue(btn, input.value));
  }

  // Leaving the field without a number makes it «نامحدود» again, as it would save.
  function settleUnlimited(input) {
    const btn = unlimitedToggleFor(input);
    if (!btn) return;
    if (!btn.hasAttribute("data-ds-empty-is-unlimited") && String(input.value).trim() === "") input.value = "0";
    syncUnlimited(btn);
  }

  /* ---------- Switch groups with counters: [data-ds-perms] ---------- */
  // Shared figure formatting (fa-number.js): a page global in the browser, a module in Node tests.
  var numbers = root.PanelNumbers || (typeof require === "function" ? require("./fa-number.js") : null);
  const faDigits = numbers.faDigits;

  // A grant with levels is a select; its «0» is the level that allows nothing.
  function isGranted(field) {
    return field.type === "checkbox" ? field.checked : field.value !== "0";
  }

  function syncPerms(box) {
    let on = 0;
    let all = 0;
    box.querySelectorAll("[data-ds-group]").forEach((group) => {
      const inputs = group.querySelectorAll('input[type="checkbox"], select[data-ds-grant]');
      const checked = Array.from(inputs).filter(isGranted).length;
      on += checked;
      all += inputs.length;
      const meta = group.querySelector("[data-ds-group-count]");
      if (meta) meta.textContent = `${faDigits(checked)} از ${faDigits(inputs.length)}`;
    });
    const total = box.querySelector("[data-ds-total]");
    if (total) total.textContent = faDigits(on);
    const of = box.querySelector("[data-ds-of]");
    if (of) of.textContent = faDigits(all);
  }

  function resetPerms(box) {
    box.querySelectorAll('input[type="checkbox"][data-default]').forEach((input) => {
      input.checked = input.getAttribute("data-default") === "1";
    });
    syncPerms(box);
  }

  /* ---------- Show when: [data-ds-show-when="#field:value,value"] follows another field ----------
     Hidden, not disabled: the hidden field still posts, so its value survives switching back.
     A checkbox reads as its value when checked and "0" when not. */
  function showWhenMatches(rule, value) {
    const cut = String(rule || "").lastIndexOf(":");
    if (cut <= 0) return true;
    return String(rule).slice(cut + 1).split(",").indexOf(String(value)) >= 0;
  }

  function fieldValue(field) {
    if (field.type === "checkbox") return field.checked ? field.value : "0";
    return field.value;
  }

  function syncShowWhen(el) {
    const rule = el.getAttribute("data-ds-show-when") || "";
    const field = qs(el.closest("form") || document, rule.slice(0, rule.lastIndexOf(":")));
    if (field) el.hidden = !showWhenMatches(rule, fieldValue(field));
  }

  /* ---------- Two-column field grids: a field without a partner takes the whole row ----------
     Fields pair up in order; a row that already spans both columns (a switch, a long field) starts a new run.
     The last field of a run with an odd count would sit beside an empty half, so it spans the row instead. */
  const PAIR_GRIDS = ".ds-grid-2, .settings-grid, .ui-modal .form-row";
  const ALONE = "ds-row-alone";

  /** cells: [{shown, fullRow}] in DOM order -> indexes of the cells that should span the row. */
  function unpairedCells(cells) {
    const alone = [];
    let run = [];
    const close = () => {
      if (run.length % 2 === 1) alone.push(run[run.length - 1]);
      run = [];
    };
    cells.forEach((cell, index) => {
      if (!cell.shown) return;
      if (cell.fullRow) close();
      else run.push(index);
    });
    close();
    return alone;
  }

  function syncPairs(grid) {
    const kids = Array.from(grid.children);
    kids.forEach((el) => el.classList.remove(ALONE));
    const cells = kids.map((el) => {
      const style = getComputedStyle(el);
      const shown = style.display !== "none" && style.position !== "absolute" && style.position !== "fixed";
      return { shown, fullRow: shown && style.gridColumnEnd === "-1" };
    });
    unpairedCells(cells).forEach((index) => kids[index].classList.add(ALONE));
  }

  function syncAllPairs(scope) {
    scope.querySelectorAll(PAIR_GRIDS).forEach(syncPairs);
  }

  /* ---------- Reveal: [data-ds-reveal="#id"] shows an optional field and hides itself ---------- */
  function reveal(btn) {
    const target = qs(document, btn.getAttribute("data-ds-reveal"));
    if (!target) return;
    target.hidden = false;
    btn.hidden = true;
    const field = target.querySelector("input, textarea, select");
    if (field) field.focus();
  }

  /* ---------- Colour dot: mirror the chosen style on the host for the dot colour ---------- */
  function syncDot(select) {
    const host = select.closest("[data-ds-dot]");
    if (!host) return;
    const opt = select.selectedOptions && select.selectedOptions[0];
    host.setAttribute("data-value", select.value);
    host.setAttribute("data-tone", (opt && opt.getAttribute("data-tone")) || "default");
  }

  /* ---------- Missing required fields: footer warning ---------- */
  function isShown(el, form) {
    for (let node = el; node && node !== form.parentNode; node = node.parentElement) {
      if (node.hidden) return false;
    }
    return true;
  }

  function fieldLabel(el) {
    if (el.getAttribute("data-ds-label")) return el.getAttribute("data-ds-label");
    const field = el.closest(".form-field");
    const text = field && field.querySelector(".ds-label-text");
    return text ? text.textContent.trim() : "";
  }

  function missingFields(form) {
    const missing = [];
    form.querySelectorAll("[required]").forEach((el) => {
      if (el.disabled || !isShown(el, form)) return;
      if (String(el.value || "").trim() === "") missing.push(el);
    });
    form.querySelectorAll("[data-ds-require-one]").forEach((box) => {
      if (!isShown(box, form)) return;
      if (!box.querySelector('input[type="checkbox"]:checked')) missing.push(box);
    });
    return missing;
  }

  function syncForm(form) {
    const missing = missingFields(form);
    const panel = form.closest(".ui-modal-panel") || document;
    const foot = panel.querySelector(`.ds-foot[data-ds-form="${form.id}"]`);
    if (foot) {
      const warn = foot.querySelector(".ds-foot-warn");
      const summary = foot.querySelector(".ds-summary");
      if (warn) {
        // Quiet until «ساختن» is pressed: an empty new form is not a mistake.
        warn.hidden = missing.length === 0 || !form.hasAttribute("data-ds-tried");
        const label = warn.querySelector("[data-ds-missing]");
        if (label && missing.length) label.textContent = fieldLabel(missing[0]);
        const count = warn.querySelector("[data-ds-missing-count]");
        if (count) count.textContent = faDigits(missing.length);
        warn._dsFirst = missing[0] || null;
      }
      if (summary) summary.hidden = missing.length > 0;
    }
  }

  /* A field inside a closed section («نام سرویس», «ساخت سرویس») cannot be seen or focused: open every one around it. */
  function openFolds(el) {
    for (let fold = el.closest("details"); fold; fold = fold.parentElement && fold.parentElement.closest("details")) fold.open = true;
  }

  function goToMissing(warn) {
    const el = warn._dsFirst;
    if (!el) return;
    openFolds(el);
    const section = el.closest(".ds-sec") || el;
    section.scrollIntoView({ behavior: "smooth", block: "start" });
    const focusable = el.matches("input, select, textarea") ? el : el.querySelector("input, button");
    if (focusable && focusable.focus) setTimeout(() => focusable.focus({ preventScroll: true }), 250);
  }

  /** The first shown group of tags that needs one chosen and has none; the browser's own check knows only single fields. */
  function emptyChoice(form) {
    return [...form.querySelectorAll("[data-ds-require-one]")]
      .find((box) => isShown(box, form) && !box.querySelector('input[type="checkbox"]:checked')) || null;
  }

  /** Open the closed part the empty group sits in, say what is missing under it, and stay on the form. */
  function askForChoice(box) {
    openFolds(box);
    let note = box.nextElementSibling;
    if (!note || !note.classList.contains("ds-need")) {
      note = document.createElement("small");
      note.className = "ds-need";
      note.setAttribute("role", "alert");
      box.after(note);
    }
    note.textContent = "حداقل یک گروه انتخاب کنید.";
    box.addEventListener("change", () => note.remove(), { once: true });
    box.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  /* Long tab rows scroll sideways on phones: bring the active tab into view. */
  function revealActiveTabs(scope) {
    scope.querySelectorAll(".ds .section-tabs").forEach((row) => {
      const active = row.querySelector("a.active, .tab-btn.active");
      if (!active || row.scrollWidth <= row.clientWidth + 1) return;
      const rowBox = row.getBoundingClientRect();
      const box = active.getBoundingClientRect();
      row.scrollLeft += box.left + box.width / 2 - (rowBox.left + rowBox.width / 2);
    });
  }

  function syncAll(scope) {
    const base = scope || document;
    base.querySelectorAll("[data-ds-choice]").forEach(syncChoice);
    base.querySelectorAll("[data-ds-unlimited]").forEach(syncUnlimited);
    base.querySelectorAll("[data-ds-perms]").forEach(syncPerms);
    base.querySelectorAll("[data-ds-dot] select").forEach(syncDot);
    base.querySelectorAll("form[data-ds-form]").forEach(syncForm);
    base.querySelectorAll("[data-ds-show-when]").forEach(syncShowWhen);
    syncAllPairs(base);
  }

  function bind() {
    document.addEventListener("click", (event) => {
      const t = event.target;
      if (!t || !t.closest) return;
      const choiceBtn = t.closest("[data-ds-choice] [data-value], [data-ds-choice] [data-ds-other]");
      if (choiceBtn) { pickChoice(choiceBtn.closest("[data-ds-choice]"), choiceBtn); return; }
      const unlimited = t.closest("[data-ds-unlimited]");
      if (unlimited) { event.preventDefault(); toggleUnlimited(unlimited); return; }
      const reset = t.closest("[data-ds-perms-reset]");
      if (reset) { const box = qs(document, reset.getAttribute("data-ds-perms-reset")); if (box) { resetPerms(box); refreshForm(box); } return; }
      const rev = t.closest("[data-ds-reveal]");
      if (rev) { reveal(rev); return; }
      const send = t.closest("button[type='submit']");
      // The footer of a modal is pinned outside its form, so the form is the button's, not its ancestor.
      if (send && send.form && send.form.matches("[data-ds-form]")) { send.form.setAttribute("data-ds-tried", ""); syncForm(send.form); return; }
      const warn = t.closest(".ds-foot-warn");
      if (warn) { event.preventDefault(); goToMissing(warn); }
    });
    // Before any other listener, so the form neither locks its button nor leaves the page.
    document.addEventListener("submit", (event) => {
      const box = event.target && event.target.querySelectorAll ? emptyChoice(event.target) : null;
      if (!box) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      askForChoice(box);
    }, true);
    const onEdit = (event) => {
      const t = event.target;
      if (!t || !t.closest) return;
      if (t.matches && t.matches("[data-ds-dot] select")) syncDot(t);
      const box = t.closest("[data-ds-perms]");
      if (box) syncPerms(box);
      document.querySelectorAll("[data-ds-choice]").forEach((g) => { if (choiceTarget(g) === t && !isTypingOther(g, t, event.type)) syncChoice(g); });
      document.querySelectorAll("[data-ds-show-when]").forEach(syncShowWhen);
      refreshForm(t);
      // Show-when rules and page scripts hide fields on change, which can leave a field without a partner.
      if (event.type === "change") syncAllPairs(document);
      if (event.type === "change" && t.matches && t.matches("[data-ds-submit-on-change]") && t.form && !t.form.matches("[data-autosave]")) {
        t.form.requestSubmit ? t.form.requestSubmit() : t.form.submit();
      }
    };
    document.addEventListener("change", onEdit);
    // The browser refuses to send a form whose invalid field it cannot show.
    document.addEventListener("invalid", (event) => { if (event.target && event.target.closest) openFolds(event.target); }, true);
    document.addEventListener("input", onEdit);
    document.addEventListener("focusin", (event) => unlockUnlimited(event.target));
    document.addEventListener("input", (event) => editUnlimited(event.target));
    document.addEventListener("focusout", (event) => settleUnlimited(event.target));
    // Fragment modals (reseller/user edit) inject HTML and fire panel:dom-ready — re-sync counters.
    document.addEventListener("panel:dom-ready", (event) => {
      const root = (event && event.detail && event.detail.root) || document;
      syncAll(root);
      revealActiveTabs(root);
    });
    syncAll(document);
    revealActiveTabs(document);
    openAddressed();
    root.addEventListener("hashchange", openAddressed);
  }

  /* A link to «/users#modal-user-create» presses the page's own button for that window, so the window is prepared as
     usual. A window the page has no button for stays closed, and the address is cleaned so a refresh does not open it again. */
  function openWindow(id) {
    const opener = document.querySelector('[data-modal-open="' + id + '"]');
    if (!opener) return;
    root.history.replaceState(root.history.state, "", root.location.pathname + root.location.search);
    opener.click();
  }

  /* A link to «…/edit#user-wallet» opens that closed section and brings it into view. */
  function openAddressed() {
    const id = (root.location.hash || "").slice(1);
    const el = id && document.getElementById(id);
    if (el && el.classList.contains("ui-modal")) { openWindow(id); return; }
    if (!el || !el.closest("details")) return;
    openFolds(el);
    el.scrollIntoView({ block: "start" });
  }

  function refreshForm(el) {
    const form = el.closest ? el.closest("form[data-ds-form]") : null;
    if (form) syncForm(form);
  }

  const api = { syncAll, syncChoice, pickChoice, isTypingOther, syncUnlimited, toggleUnlimited, unlockUnlimited, editUnlimited, settleUnlimited, syncForm, missingFields, emptyChoice, faDigits, resetPerms, syncPerms, openFolds, showWhenMatches, unpairedCells };
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    root.PanelDs = api;
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
    else bind();
  }
})(typeof window !== "undefined" ? window : globalThis);
