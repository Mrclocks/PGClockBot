/* PasarGuard connection fields (setup wizard and panel settings): warns when the web panel port equals
   PasarGuard's port, and sends only the picked sign-in method's secret (an API key, or a username and
   password — never both).

   Markup:
   - [data-pg-port-warn] box, hidden until the ports clash. Each side is a field (data-port-input /
     data-url-input, a selector inside the same form) or a fixed value (data-port-value / data-url-value).
     A field side may carry its saved value (data-port-saved / data-url-saved): while it still holds it, a
     clash was already accepted and the server does not ask again, so neither does the page.
     A checkbox named allow_same_port inside the box is turned off whenever the ports stop clashing.
   - [data-pg-panel-warn] box, shown when the server answers that these fields lead to another panel. Its
     checkbox allow_other_panel accepts only that address: a new address hides the box and turns it off.
   - select[data-pg-auth] holds the method; inputs with data-pg-secret="api_key" | "password" are the secrets,
     and the one the method does not use is emptied when the method changes and before the form is sent. */
(function () {
  "use strict";

  const DEFAULT_PORTS = { "http:": 80, "https:": 443 };

  /** The port PasarGuard's address uses: the explicit one, else the scheme's default; null when unreadable. */
  function pgUrlPort(raw) {
    const text = String(raw == null ? "" : raw).trim();
    if (!text) return null;
    let url;
    try {
      url = new URL(text);
    } catch (_) {
      return null;
    }
    if (url.port) return parseInt(url.port, 10);
    return DEFAULT_PORTS[url.protocol] || null;
  }

  /** Whether the web panel port would be the same as PasarGuard's. */
  function portClashes(webPort, pgUrl) {
    const port = parseInt(String(webPort == null ? "" : webPort).trim(), 10);
    if (!port) return false;
    return pgUrlPort(pgUrl) === port;
  }

  /** Whether a secret field belongs to a method other than the picked one. */
  function isUnusedSecret(secretMethod, pickedMethod) {
    return String(secretMethod || "") !== String(pickedMethod || "");
  }

  function sideValue(box, name) {
    const fixed = box.getAttribute("data-" + name + "-value");
    if (fixed != null) return fixed;
    const form = box.closest("form") || document;
    const field = form.querySelector(box.getAttribute("data-" + name + "-input") || "");
    return field ? field.value : "";
  }

  function isUnchanged(box, name) {
    const saved = box.getAttribute("data-" + name + "-saved");
    return saved != null && String(sideValue(box, name)).trim() === saved.trim();
  }

  function syncPortWarning(box) {
    const untouched = isUnchanged(box, "port") || isUnchanged(box, "url");
    const clash = !untouched && portClashes(sideValue(box, "port"), sideValue(box, "url"));
    box.hidden = !clash;
    const allow = box.querySelector('input[name="allow_same_port"]');
    if (!clash && allow) allow.checked = false;
  }

  const WARNING_BOXES = { same_port: "[data-pg-port-warn]", other_panel: "[data-pg-panel-warn]" };

  /** Selector of the box for a warning the server asks to confirm; null for any other answer. */
  function warningBox(confirm) {
    return Object.prototype.hasOwnProperty.call(WARNING_BOXES, confirm) ? WARNING_BOXES[confirm] : null;
  }

  /** Show the warning the server answered with (it also covers a clash the page could not see). */
  function revealWarning(form, confirm, message) {
    const selector = warningBox(confirm);
    const box = selector && (form || document).querySelector(selector);
    if (!box) return;
    // What was found and what to do next belongs beside the confirmation, not only at the top of the page.
    const text = box.querySelector("[data-pg-warn-text]");
    if (text && message) text.textContent = message;
    box.hidden = false;
    box.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  function dropPanelWarning(form) {
    const box = form.querySelector("[data-pg-panel-warn]");
    if (!box) return;
    box.hidden = true;
    box.querySelector('input[name="allow_other_panel"]').checked = false;
  }

  function clearUnusedSecrets(form) {
    const select = form.querySelector("select[data-pg-auth]");
    if (!select) return;
    form.querySelectorAll("[data-pg-secret]").forEach((field) => {
      if (isUnusedSecret(field.getAttribute("data-pg-secret"), select.value)) field.value = "";
    });
  }

  function bind() {
    // A clash the server reported stays visible; the others follow the fields as they are now.
    document.querySelectorAll("[data-pg-port-warn][hidden]").forEach(syncPortWarning);
    document.addEventListener("input", (event) => {
      const form = event.target && event.target.form;
      if (form) form.querySelectorAll("[data-pg-port-warn]").forEach(syncPortWarning);
      if (form && event.target.name === "PG_BASE_URL") dropPanelWarning(form);
    });
    document.addEventListener("change", (event) => {
      const t = event.target;
      if (t && t.matches && t.matches("select[data-pg-auth]") && t.form) clearUnusedSecrets(t.form);
    });
    // Capture phase: runs before the page's own submit handler reads the form.
    document.addEventListener("submit", (event) => {
      if (event.target && event.target.querySelector) clearUnusedSecrets(event.target);
    }, true);
  }

  const api = { pgUrlPort, portClashes, isUnusedSecret, warningBox, revealWarning };
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    window.PgConnection = api;
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
    else bind();
  }
})();
