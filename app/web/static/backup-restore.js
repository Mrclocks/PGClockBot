/* Backup / restore settings page: the create form's .env confirm, the restore check of one backup
   (GET /backup/preflight/<id>), the typed confirm word, and the restore progress with the wait for
   the service restart. All server text is written with textContent. */
(function (root) {
  "use strict";

  const LEVELS = {
    ok: { tone: "ok", label: "آماده" },
    info: { tone: "neutral", label: "اطلاع" },
    warn: { tone: "warn", label: "توجه" },
    block: { tone: "danger", label: "مانع" },
  };
  const CHANNEL_LABELS = { main: "پایدار", dev: "توسعه" };
  /* The five stages under the clock, by the step the server reports. Going back to how things were has none. */
  const STAGE_OF_STEP = { validate: 0, tools: 0, safety: 1, db: 2, migrate: 2, env: 3, uploads: 3, restart: 4, done: 5 };
  const RESTART_MSG = "سرویس در حال راه‌اندازی مجدد است — ممکن است چند دقیقه طول بکشد. از صفحه خارج نشوید و رفرش نکنید.";
  const STAY_WARN = "لطفاً تا پایان عملیات از این صفحه خارج نشوید و صفحه را رفرش نکنید.";
  const POLL_MS = 1500;
  const MANUAL_RESTART_AFTER_MS = 180000;

  /* A proxy or an expired session can answer with HTML; that must read as "no answer", not throw. */
  function parseJson(text) {
    try {
      return text ? JSON.parse(text) : null;
    } catch (_) {
      return null;
    }
  }

  function levelInfo(level) {
    return LEVELS[level] || LEVELS.info;
  }

  /* The fact rows of a report: [label, value, ltr] (values are plain text). */
  function factRows(facts) {
    if (!facts) return [];
    const rows = [
      ["تاریخ ساخت", facts.created_at_label || "—", false],
      ["نسخهٔ پنل", "v" + (facts.app_version || "—"), true],
      ["حجم", facts.size_label || facts.size_human || "—", false],
      ["فایل .env", facts.include_env ? "دارد" : "ندارد", false],
    ];
    if (facts.public_host) rows.push(["دامنهٔ پنل", facts.public_host, true]);
    if (facts.note) rows.push(["یادداشت", facts.note, false]);
    return rows;
  }

  function canStart(report, phrase, expected) {
    return !!(report && report.can_restore && expected && String(phrase || "").trim() === expected);
  }

  function channelLabel(channel) {
    return CHANNEL_LABELS[channel] || CHANNEL_LABELS.main;
  }

  /* "done", "now" or "next" for the stage at ``index``; "" when the step is on no stage. */
  function stageState(stepKey, index) {
    const at = STAGE_OF_STEP[stepKey];
    if (at === undefined) return "";
    if (index < at) return "done";
    return index === at ? "now" : "next";
  }

  function setText(button, text) {
    if (typeof root.setButtonText === "function") root.setButtonText(button, text);
    else button.textContent = text;
  }

  function flash(message) {
    if (typeof root.showFlash === "function") root.showFlash(message, "err");
  }

  function line(title, detail, tail) {
    const li = document.createElement("li");
    const copy = document.createElement("span");
    copy.className = "bc-line-copy";
    const strong = document.createElement("strong");
    strong.textContent = title;
    copy.append(strong);
    if (detail) {
      const small = document.createElement("small");
      small.textContent = detail;
      copy.append(small);
    }
    li.append(copy, tail);
    return li;
  }

  function factLine(row) {
    const value = document.createElement("span");
    value.className = "bc-line-value";
    value.textContent = row[1];
    if (row[2]) value.dir = "ltr";
    return line(row[0], "", value);
  }

  function checkLine(check) {
    const info = levelInfo(check.level);
    const badge = document.createElement("span");
    badge.className = "badge " + info.tone;
    badge.textContent = info.label;
    return line(check.title || "", check.detail || "", badge);
  }

  /* ---- create form: .env needs a second confirm ---- */
  function bootCreate() {
    const form = document.getElementById("backup-create-form");
    const includeEnv = document.getElementById("backup-include-env");
    const confirmEnv = document.getElementById("backup-confirm-include-env");
    const wrap = document.getElementById("backup-env-confirm-wrap");
    if (!form || !includeEnv || !wrap) return;
    function sync() {
      wrap.hidden = !includeEnv.checked;
      if (!includeEnv.checked && confirmEnv) confirmEnv.checked = false;
    }
    includeEnv.addEventListener("change", sync);
    sync();
    form.addEventListener("submit", function (event) {
      if (includeEnv.checked && confirmEnv && !confirmEnv.checked) {
        event.preventDefault();
        event.stopImmediatePropagation();
        wrap.hidden = false;
        flash("برای بکاپ با .env باید تأیید امنیتی دوم را روشن کنید.");
      }
    });
  }

  function bootBusyForms(page) {
    ["backup-now-form", "backup-create-form", "backup-upload-form"].forEach(function (id) {
      const form = document.getElementById(id);
      if (!form) return;
      form.addEventListener("submit", function (event) {
        if (event.defaultPrevented) return;
        const label = form.getAttribute("data-busy-label") || "در حال انجام…";
        page.setBusy(form, true, label);
      });
    });
  }

  /* ---- restore progress ---- */
  function createPage() {
    const el = function (id) { return document.getElementById(id); };
    const card = el("backup-restore-root");
    const state = {
      timer: null, waitingRestart: false, sawDown: false, restartAt: 0,
      baselineBoot: null, baselinePid: null, blockLeave: false,
    };

    root.addEventListener("beforeunload", function (event) {
      if (!state.blockLeave) return;
      event.preventDefault();
      event.returnValue = STAY_WARN;
    });

    const drawn = root.PanelProgress.read(el("backup-restore-fill"));
    const page = {
      card: card,
      percent: drawn.percent,
      stage: drawn.at,
      state: state,
      setBusy: function (form, busy, label) {
        const button = form && form.querySelector('button[type="submit"]');
        if (!button) return;
        button.disabled = !!busy;
        if (busy && label) {
          if (!button.dataset.idleLabel) button.dataset.idleLabel = button.textContent;
          setText(button, label);
        } else if (!busy && button.dataset.idleLabel) {
          setText(button, button.dataset.idleLabel);
        }
      },
      /* The card says that it failed; the reason stands under it. */
      showFailure: function (title, message) {
        const hero = el("backup-restore-card");
        const box = el("backup-op-status");
        if (hero) { hero.dataset.tone = "err"; hero.dataset.running = "0"; }
        page.drawBar("err");
        if (!box) return;
        box.hidden = false;
        el("backup-op-title").textContent = title;
        el("backup-op-msg").textContent = message || "";
        if (el("backup-restore-state")) el("backup-restore-state").textContent = "";
      },
      showRunning: function () {
        const hero = el("backup-restore-card");
        if (!hero) return;
        card.hidden = false;
        hero.dataset.tone = "brand";
        hero.dataset.running = "1";
        el("backup-op-status").hidden = true;
      },
      setPercent: function (pct) {
        page.percent = pct;
        page.drawBar("");
      },
      /* The bar keeps the stage it was in when the restore stops or is undone. */
      drawBar: function (tone) {
        root.PanelProgress.show(el("backup-restore-fill"), { percent: page.percent, at: page.stage, tone: tone, number: el("backup-restore-percent") });
      },
      markSteps: function (stepKey) {
        const steps = el("backup-restore-steps");
        if (!steps) return;
        const known = stageState(stepKey, 0) !== "";
        steps.hidden = !known;
        if (!known) return;
        page.stage = STAGE_OF_STEP[stepKey];
        page.drawBar("");
        steps.querySelectorAll("[data-step]").forEach(function (row, index) { row.dataset.state = stageState(stepKey, index); });
      },
      setStep: function (label, message) {
        const stepLabel = el("backup-restore-step-label");
        const stateEl = el("backup-restore-state");
        if (stepLabel && label !== null) stepLabel.textContent = label;
        if (stateEl) stateEl.textContent = message && message !== label ? message : "";
      },
      setSafety: function (safetyId) {
        const safety = el("backup-restore-safety");
        if (!safety || !safetyId) return;
        safety.hidden = false;
        safety.querySelector("code").textContent = String(safetyId);
      },
    };
    return page;
  }

  function stopPoll(page) {
    clearInterval(page.state.timer);
    page.state.timer = null;
  }

  function lockForms(page, busy, label) {
    page.setBusy(document.getElementById("backup-restore-form"), busy, label);
  }

  function markRestart(page, message) {
    page.showRunning();
    page.state.blockLeave = true;
    lockForms(page, true, "در حال راه‌اندازی مجدد…");
    page.setStep("راه‌اندازی مجدد سرویس", message || RESTART_MSG);
    page.setPercent(98);
    page.markSteps("restart");
  }

  async function probeHealth() {
    try {
      const response = await fetch("/health/detail?_=" + Date.now(), { cache: "no-store", credentials: "same-origin" });
      return response.ok ? await response.json() : null;
    } catch (_) {
      return null;
    }
  }

  async function fetchStatus() {
    try {
      const response = await fetch("/backup/status", { credentials: "same-origin", cache: "no-store" });
      return response.ok ? await response.json() : null;
    } catch (_) {
      return null;
    }
  }

  function processChanged(page, health) {
    const s = page.state;
    if (!health) return false;
    if (s.baselineBoot && health.boot_id && String(health.boot_id) !== s.baselineBoot) return true;
    return !!(s.baselinePid && health.pid && Number(health.pid) !== s.baselinePid);
  }

  function finishReload(page) {
    page.state.waitingRestart = false;
    page.state.blockLeave = false;
    stopPoll(page);
    const url = new URL(root.location.href);
    url.searchParams.set("tab", "backup");
    url.searchParams.set("section", "restore");
    url.searchParams.delete("check");
    url.searchParams.set("ok", "ریستور با موفقیت انجام شد");
    root.setTimeout(function () { root.location.href = url.pathname + "?" + url.searchParams.toString(); }, 400);
  }

  async function beginWaitingRestart(page, status) {
    const s = page.state;
    if (s.waitingRestart) return;
    s.waitingRestart = true;
    s.sawDown = false;
    s.restartAt = Date.now();
    markRestart(page);
    if (status && status.pre_boot_id) s.baselineBoot = String(status.pre_boot_id);
    const first = await probeHealth();
    if (!s.baselineBoot && first && first.boot_id) s.baselineBoot = String(first.boot_id);
    if (first && first.pid) s.baselinePid = Number(first.pid);
    if (status && status.pre_boot_id && processChanged(page, first)) {
      finishReload(page);
      return;
    }
    startPoll(page);
  }

  function applyFailure(page, status) {
    lockForms(page, false);
    page.state.blockLeave = false;
    page.card.hidden = false;
    page.showFailure(status.restart_required ? "راه‌اندازی دستی لازم است" : "ریستور ناموفق",
      status.message || status.error || "خطای ناشناخته");
    stopPoll(page);
  }

  function applyWhileWaiting(page, status) {
    if (status.awaiting_restart || status.state === "running") {
      markRestart(page);
      return;
    }
    if (status.state === "error" || status.restart_required) {
      page.state.waitingRestart = false;
      applyFailure(page, status);
      return;
    }
    if (status.state === "idle" || status.state === "done") finishReload(page);
  }

  function applyStatus(page, status) {
    if (!status || !status.state || status.state === "idle") return;
    page.setSafety(status.safety_id);
    if (status.pre_boot_id && !page.state.baselineBoot) page.state.baselineBoot = String(status.pre_boot_id);
    if (page.state.waitingRestart) {
      applyWhileWaiting(page, status);
      return;
    }
    if (status.awaiting_restart) {
      beginWaitingRestart(page, status);
      return;
    }
    if (status.stage_key in STAGE_OF_STEP) page.stage = STAGE_OF_STEP[status.stage_key];
    page.setPercent(Number(status.percent || 0));
    page.setStep(status.step || status.message || (status.state === "running" ? "در حال ریستور…" : "آماده"), status.message);
    if (status.step_key) page.markSteps(status.step_key);
    if (status.state === "running") {
      page.showRunning();
      page.state.blockLeave = true;
      lockForms(page, true, "در حال ریستور…");
    } else if (status.state === "error" || status.restart_required) {
      applyFailure(page, status);
    } else if (status.state === "done") {
      lockForms(page, false);
      finishReload(page);
    }
  }

  async function pollRestart(page) {
    const s = page.state;
    const health = await probeHealth();
    if (!health) {
      s.sawDown = true;
      const late = Date.now() - s.restartAt > MANUAL_RESTART_AFTER_MS;
      markRestart(page, late ? RESTART_MSG + " در صورت نیاز: sudo systemctl restart pgclockbot" : RESTART_MSG);
      return;
    }
    if (processChanged(page, health)) {
      finishReload(page);
      return;
    }
    if (s.sawDown) {
      markRestart(page, "سرویس برگشت؛ در حال تأیید…");
      return;
    }
    markRestart(page, "منتظر راه‌اندازی مجدد…");
    const status = await fetchStatus();
    if (status && !status.awaiting_restart) applyStatus(page, status);
  }

  async function poll(page) {
    if (page.state.waitingRestart) {
      await pollRestart(page);
      return;
    }
    const status = await fetchStatus();
    if (!status) return;
    applyStatus(page, status);
    if (status.state === "error" || (status.state === "done" && !status.awaiting_restart)) stopPoll(page);
  }

  function startPoll(page) {
    if (page.state.timer) return;
    page.state.timer = root.setInterval(function () { if (!document.hidden) poll(page); }, POLL_MS);
    poll(page);
  }

  /* ---- restore check modal ---- */
  function bootCheck(page) {
    const form = document.getElementById("backup-restore-form");
    if (!form) return;
    const expected = form.getAttribute("data-phrase") || "";
    const phrase = document.getElementById("backup-restore-phrase");
    const button = document.getElementById("backup-restore-btn");
    const stateEl = document.getElementById("backup-check-state");
    const factsEl = document.getElementById("backup-check-facts");
    const listEl = document.getElementById("backup-check-list");
    const result = document.getElementById("backup-check-result");
    const confirmSec = document.getElementById("backup-check-confirm");
    const update = document.getElementById("backup-check-update");
    const channel = document.getElementById("backup-check-channel");
    const envSwitch = document.getElementById("backup-restore-env");
    let report = null;
    let backupId = "";
    let requestNo = 0;

    function sync() {
      if (button) button.disabled = !canStart(report, phrase && phrase.value, expected);
    }

    function reset(message) {
      report = null;
      if (stateEl) { stateEl.hidden = false; stateEl.textContent = message; }
      if (factsEl) { factsEl.hidden = true; factsEl.replaceChildren(); }
      if (listEl) listEl.replaceChildren();
      if (result) result.hidden = true;
      if (confirmSec) confirmSec.hidden = true;
      if (update) update.hidden = true;
      if (phrase) phrase.value = "";
      sync();
    }

    function render(data) {
      report = data;
      if (stateEl) stateEl.hidden = true;
      const facts = factRows(data.facts);
      if (factsEl) { factsEl.replaceChildren.apply(factsEl, facts.map(factLine)); factsEl.hidden = !facts.length; }
      if (stateEl && !facts.length) { stateEl.hidden = false; stateEl.textContent = "این فایل بکاپ قابل خواندن نیست."; }
      if (listEl) listEl.replaceChildren.apply(listEl, (data.checks || []).map(checkLine));
      if (result) result.hidden = false;
      if (update) update.hidden = !data.update_channel;
      if (channel) channel.textContent = channelLabel(data.update_channel);
      if (confirmSec) confirmSec.hidden = !data.can_restore;
      if (envSwitch) envSwitch.checked = !!(data.facts && data.facts.include_env);
      sync();
    }

    async function load(id) {
      const mine = ++requestNo;
      backupId = id;
      form.action = "/backup/restore/" + encodeURIComponent(id);
      reset("در حال بررسی بکاپ…");
      let data = null;
      try {
        const response = await fetch("/backup/preflight/" + encodeURIComponent(id), {
          credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" },
        });
        data = await response.json();
      } catch (_) {
        data = null;
      }
      if (mine !== requestNo) return;
      if (!data || !data.ok) {
        reset((data && data.error) || "بررسی بکاپ ممکن نشد؛ اتصال را بررسی کنید و دوباره تلاش کنید.");
        return;
      }
      render(data);
    }

    document.addEventListener("click", function (event) {
      const opener = event.target.closest("[data-backup-check]");
      if (opener) load(opener.getAttribute("data-backup-check") || "");
    });
    if (phrase) {
      phrase.addEventListener("input", sync);
      phrase.addEventListener("change", sync);
    }

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (!backupId || !canStart(report, phrase && phrase.value, expected)) return;
      startRestore(page, form);
    });

    const wanted = new URLSearchParams(root.location.search).get("check");
    if (wanted) {
      const opener = Array.prototype.find.call(document.querySelectorAll("[data-backup-check]"), function (b) {
        return b.getAttribute("data-backup-check") === wanted;
      });
      if (opener && !page.state.blockLeave) opener.click();
    }
  }

  function startError(page, form, message) {
    lockForms(page, false);
    page.state.blockLeave = false;
    page.showFailure("ریستور ناموفق", message);
  }

  async function startRestore(page, form) {
    const modal = document.getElementById("modal-backup-restore");
    if (modal) {
      const close = modal.querySelector("[data-modal-close]");
      if (close) close.click(); else modal.hidden = true;
    }
    page.showRunning();
    page.setPercent(0);
    page.markSteps("validate");
    lockForms(page, true, "شروع ریستور…");
    page.state.blockLeave = true;
    page.state.waitingRestart = false;
    page.state.baselineBoot = null;
    page.state.baselinePid = null;
    if (page.card) page.card.scrollIntoView({ block: "start", behavior: "smooth" });
    let data = null;
    let response = null;
    try {
      if (typeof root.panelEnsureCsrfField === "function") root.panelEnsureCsrfField(form);
      response = await fetch(form.action, {
        method: "POST", credentials: "same-origin", body: new FormData(form),
        headers: { Accept: "application/json", "X-Requested-With": "fetch" },
      });
      data = parseJson(await response.text());
    } catch (_) {
      data = null;
    }
    if (!response) {
      startError(page, form, "خطا در شروع ریستور — اتصال یا نشست را بررسی کنید");
      return;
    }
    if (!data || typeof data !== "object" || !data.ok) {
      const fallback = response.status === 403
        ? "نشست امنیتی منقضی شده؛ صفحه را تازه کنید و دوباره تلاش کنید."
        : "شروع ریستور ممکن نشد";
      startError(page, form, (data && data.error) || fallback);
      return;
    }
    if (data.status) applyStatus(page, data.status);
    startPoll(page);
  }

  function boot() {
    bootCreate();
    const page = createPage();
    bootBusyForms(page);
    const card = page.card;
    if (card) {
      const fill = document.getElementById("backup-restore-fill");
      if (fill) page.setPercent(Number(fill.getAttribute("data-percent") || 0));
      if (card.dataset.running === "1") {
        page.markSteps(card.dataset.stepKey || "validate");
        startPoll(page);
      }
      const ok = new URLSearchParams(root.location.search).get("ok");
      if (!ok && card.dataset.awaitingRestart === "1") beginWaitingRestart(page, { pre_boot_id: card.dataset.preBoot || "" });
    }
    bootCheck(page);
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden && page.state.timer) poll(page);
    });
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { parseJson: parseJson, levelInfo: levelInfo, factRows: factRows, canStart: canStart, channelLabel: channelLabel, stageState: stageState };
    return;
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})(typeof window !== "undefined" ? window : globalThis);
