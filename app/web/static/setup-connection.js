/* Setup wizard, PasarGuard step: warns when the web panel port equals PasarGuard's port, and keeps only the
   picked sign-in method's secret (an API key, or a username and password — never both). */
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

  /** The secret field the picked method does not use; its value must not be sent. */
  function unusedSecretName(method) {
    return method === "api_key" ? "pg_password" : "pg_api_key";
  }

  function syncPortWarning(form) {
    const box = document.getElementById("setup-port-warn");
    if (!box || !form.web_port || !form.pg_base_url) return;
    const clash = portClashes(form.web_port.value, form.pg_base_url.value);
    box.hidden = !clash;
    if (!clash && form.allow_same_port) form.allow_same_port.checked = false;
  }

  function clearUnusedSecret(form) {
    const method = form.pg_auth_method ? form.pg_auth_method.value : "";
    const field = form.elements[unusedSecretName(method)];
    if (field) field.value = "";
  }

  function bind() {
    const form = document.querySelector('form[data-step="3"]');
    if (!form) return;
    form.addEventListener("input", (event) => {
      const name = event.target && event.target.name;
      if (name === "web_port" || name === "pg_base_url") syncPortWarning(form);
    });
    form.addEventListener("change", (event) => {
      if (event.target && event.target.name === "pg_auth_method") clearUnusedSecret(form);
    });
    // A port clash the server reported stays visible; otherwise follow the fields as they are now.
    const box = document.getElementById("setup-port-warn");
    if (box && box.hidden) syncPortWarning(form);
  }

  const api = { pgUrlPort, portClashes, unusedSecretName };
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    window.SetupConnection = api;
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
    else bind();
  }
})();
