/* First-run wizard migration page: copy the old server's command, and follow the server's progress until the
   phase changes; the page itself is rendered by the server for each phase. */
(function (root) {
  "use strict";

  const STEP_ORDER = ["users", "balances", "services", "history", "representatives", "verify"];
  const POLL_MS = 2500;
  /* Phases that change without the operator pressing anything on this page. */
  const WATCHED = ["empty", "checking", "importing"];

  function stepMark(current, key) {
    const at = STEP_ORDER.indexOf(current);
    const index = STEP_ORDER.indexOf(key);
    if (at < 0 || index < 0) return "";
    if (index < at) return "is-done";
    return index === at ? "is-on" : "";
  }

  /* What one status answer means: "wait", "reload" (the phase moved on) or "leave" (the wizard is closed). */
  function outcome(shown, answer) {
    if (!answer) return "wait";
    if (answer.gone) return "leave";
    return answer.phase && answer.phase !== shown ? "reload" : "wait";
  }

  function canStart(isConfirmed, isChanged) { return Boolean(isConfirmed) && !isChanged; }

  async function readStatus() {
    try {
      const response = await fetch("/setup/migrate/status", { credentials: "same-origin", cache: "no-store" });
      if (response.redirected || response.status === 403) return { gone: true };
      return response.ok ? await response.json() : null;
    } catch (_) {
      return null;
    }
  }

  function bootPolling() {
    const page = document.getElementById("setup-migrate");
    const shown = page ? page.getAttribute("data-phase") : "";
    if (WATCHED.indexOf(shown) < 0) return;
    let isUploading = false;
    page.addEventListener("submit", function () { isUploading = true; });
    let isReading = false;
    async function tick() {
      if (isReading || isUploading) return;
      isReading = true;
      const answer = await readStatus();
      isReading = false;
      const next = outcome(shown, answer);
      if (next === "wait") {
        if (answer) markSteps(answer.step);
        return;
      }
      if (isUploading) return;
      clearInterval(timer);
      root.location.replace(next === "leave" ? "/" : "/setup/migrate");
    }
    const timer = root.setInterval(function () { if (!document.hidden) tick(); }, POLL_MS);
    tick();
  }

  function markSteps(current) {
    document.querySelectorAll("#setup-migrate-progress li[data-step]").forEach(function (li) {
      li.className = stepMark(current, li.getAttribute("data-step"));
    });
  }

  function bootForms() {
    document.querySelectorAll("form[data-migrate-busy]").forEach(function (form) {
      form.addEventListener("submit", function () {
        const button = form.querySelector("button[type=submit]");
        if (!button) return;
        button.disabled = true;
        button.textContent = form.getAttribute("data-migrate-busy");
      });
    });
    const confirm = document.getElementById("setup-migrate-confirm");
    const start = document.getElementById("setup-migrate-start");
    if (confirm && start) {
      const options = document.getElementById("setup-migrate-options");
      const stale = document.getElementById("setup-migrate-stale");
      let isChanged = false;
      const sync = function () {
        start.disabled = !canStart(confirm.checked, isChanged);
        if (stale) stale.hidden = !isChanged;
      };
      confirm.addEventListener("change", sync);
      /* The import follows the last check, so an option changed since then needs a new check first. */
      if (options) options.addEventListener("input", function () { isChanged = true; sync(); });
      sync();
    }
    const file = document.querySelector("[data-migrate-file]");
    const name = document.querySelector("[data-migrate-file-name]");
    if (file && name) {
      file.addEventListener("change", function () {
        name.textContent = file.files && file.files[0] ? file.files[0].name : "فایلی انتخاب نشده";
      });
    }
  }

  /* navigator.clipboard needs HTTPS and a permission; the wizard usually runs on plain HTTP, so copying the
     selected text is the fallback. */
  async function copyText(input) {
    if (root.navigator.clipboard && root.isSecureContext) {
      try {
        await root.navigator.clipboard.writeText(input.value);
        return true;
      } catch (_) { /* refused: copy the selection instead */ }
    }
    input.focus({ preventScroll: true });
    input.select();
    return document.execCommand("copy");
  }

  function bootCopy() {
    const button = document.getElementById("setup-migrate-copy");
    const input = document.getElementById("setup-migrate-command");
    if (!button || !input) return;
    const label = button.querySelector("span");
    button.addEventListener("click", async function () {
      /* When the browser refuses both ways the command stays selected, ready for a manual copy. */
      label.textContent = (await copyText(input)) ? "کپی شد" : "کپی نشد";
      root.setTimeout(function () { label.textContent = "کپی"; }, 2000);
    });
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { outcome: outcome, stepMark: stepMark, canStart: canStart };
    return;
  }
  function boot() { bootForms(); bootCopy(); bootPolling(); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})(typeof window !== "undefined" ? window : globalThis);
