/* First-run wizard restore page: the typed confirm word, and the progress of a running restore until the
   restored panel answers and the wizard hands out the login link. Server text is written with textContent. */
(function (root) {
  "use strict";

  const STEP_ORDER = ["validate", "tools", "safety", "db", "migrate", "env", "uploads", "rollback", "restart", "done"];
  const POLL_MS = 2000;
  const RESTART_TEXT = "سرویس در حال راه‌اندازی مجدد با اطلاعات بکاپ است…";

  function stepMark(current, key) {
    const at = STEP_ORDER.indexOf(current);
    const index = STEP_ORDER.indexOf(key);
    if (at < 0 || index < 0) return "";
    if (index < at) return "is-done";
    return index === at ? "is-on" : "";
  }

  /* What one status answer means for the page: "progress", "restart", "done", "continue" or "failed". */
  function outcome(status) {
    if (!status) return "restart";
    if (status.finish) return status.finish.complete ? "done" : "continue";
    if (status.awaiting_restart) return "restart";
    if (status.state === "error" || status.restart_required) return "failed";
    return status.state === "running" ? "progress" : "restart";
  }

  /* Only a same-site path or an http(s) URL is followed from the server's answer. */
  function safeTarget(target, fallback) {
    const text = String(target || "");
    return /^(\/(?!\/)|https?:\/\/)/i.test(text) ? text : fallback;
  }

  function bootConfirm() {
    const form = document.getElementById("setup-restore-form");
    const phrase = document.getElementById("setup-restore-phrase");
    const button = document.getElementById("setup-restore-start");
    if (!form || !phrase || !button) return;
    const expected = form.getAttribute("data-phrase") || "";
    function sync() { button.disabled = phrase.value.trim() !== expected; }
    phrase.addEventListener("input", sync);
    sync();
    form.addEventListener("submit", function (event) {
      if (phrase.value.trim() !== expected) { event.preventDefault(); return; }
      button.disabled = true;
      button.textContent = "شروع ریستور…";
    });
  }

  function bootUpload() {
    const form = document.getElementById("setup-restore-upload");
    const button = document.getElementById("setup-restore-upload-btn");
    if (!form || !button) return;
    form.addEventListener("submit", function () {
      button.disabled = true;
      button.textContent = "در حال آپلود و بررسی…";
    });
  }

  function show(id, href) {
    ["setup-restore-progress", "setup-restore-done", "setup-restore-continue"].forEach(function (other) {
      const el = document.getElementById(other);
      if (el) el.hidden = other !== id;
    });
    if (href) {
      const link = document.querySelector("#" + id + " a.btn");
      if (link) link.href = href;
    }
  }

  function render(card, status) {
    const message = document.getElementById("setup-restore-message");
    // Undoing a failed restore has no stage of its own: the bar turns red where it stopped.
    const isUndone = status.step_key === "rollback";
    const bar = document.getElementById("setup-restore-fill");
    root.PanelProgress.show(bar, { percent: isUndone ? bar.getAttribute("aria-valuenow") : status.percent, tone: isUndone ? "err" : "" });
    if (message) message.textContent = status.message || status.step || "در حال ریستور…";
    card.querySelectorAll("li[data-step]").forEach(function (li) {
      li.classList.remove("is-done", "is-on");
      const mark = stepMark(status.step_key, li.getAttribute("data-step"));
      if (mark) li.classList.add(mark);
    });
  }

  async function readStatus() {
    try {
      const response = await fetch("/setup/restore/status", { credentials: "same-origin", cache: "no-store" });
      // Setup already completed (the wizard paths now lead to the panel) or the setup link expired.
      if (response.redirected || response.status === 403) return { gone: true, url: response.redirected ? response.url : "" };
      if (!response.ok) return null;
      return await response.json();
    } catch (_) {
      return null;
    }
  }

  function bootProgress() {
    const card = document.getElementById("setup-restore-progress");
    if (!card || card.getAttribute("data-running") !== "1") return;
    render(card, { percent: card.getAttribute("data-percent"), message: "" });
    const message = document.getElementById("setup-restore-message");
    let timer = null;
    async function tick() {
      const status = await readStatus();
      if (status && status.gone) {
        clearInterval(timer);
        show("setup-restore-done", safeTarget(status.url, "/login"));
        return;
      }
      const next = outcome(status);
      if (next === "done" || next === "continue") {
        clearInterval(timer);
        show("setup-restore-" + next, safeTarget(status.finish.target, next === "done" ? "/login" : "/setup?step=2"));
      } else if (next === "failed") {
        clearInterval(timer);
        root.location.replace("/setup/restore");
      } else if (next === "restart") {
        if (message) message.textContent = RESTART_TEXT;
        render(card, { percent: 98, step_key: "restart", message: RESTART_TEXT });
      } else {
        render(card, status);
      }
    }
    timer = root.setInterval(function () { if (!document.hidden) tick(); }, POLL_MS);
    tick();
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { outcome: outcome, stepMark: stepMark, safeTarget: safeTarget };
    return;
  }
  function boot() { bootConfirm(); bootUpload(); bootProgress(); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})(typeof window !== "undefined" ? window : globalThis);
