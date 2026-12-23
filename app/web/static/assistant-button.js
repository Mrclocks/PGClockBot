/* The assistant's button: fetches the window, its styles and its script on the first tap, and nothing before. */
(function (root) {
  "use strict";

  /** The customer whose page is open, or 0. */
  function customerFrom(path) {
    const found = /^\/users\/(\d{1,10})(?:\/|$)/.exec(String(path || ""));
    return found ? Number(found[1]) : 0;
  }

  /** The panel section that is open, such as "plans"; "" on the dashboard. */
  function sectionFrom(path) {
    const found = /^\/([a-z-]{1,32})(?:\/|$)/.exec(String(path || ""));
    return found ? found[1] : "";
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { customerFrom, sectionFrom };
    return;
  }

  const doc = root.document;
  const button = doc.querySelector("[data-assistant-button]");
  if (!button) return;
  const weak = root.panelMotion && root.panelMotion.isWeakDevice(root.navigator);
  doc.documentElement.classList.toggle("asst-weak", Boolean(weak));

  function load(tag, attributes) {
    return new Promise((resolve, reject) => {
      const el = doc.createElement(tag);
      Object.assign(el, attributes, { onload: resolve, onerror: () => { el.remove(); reject(new Error("asset")); } });
      doc.head.appendChild(el);
    });
  }

  async function fetchWindow(customer, section) {
    const response = await fetch(`/assistant/window?customer=${customer}&page=${section}`, { headers: { Accept: "text/html" } });
    if (response.redirected) throw new Error("signed out");
    if (response.status === 404) return "";
    if (!response.ok) throw new Error("window");
    return response.text();
  }

  async function firstOpen() {
    button.setAttribute("aria-busy", "true");
    const customer = customerFrom(root.location.pathname);
    const section = sectionFrom(root.location.pathname);
    try {
      const [html] = await Promise.all([
        fetchWindow(customer, section),
        load("link", { rel: "stylesheet", href: button.dataset.css }),
        root.panelAssistant ? null : load("script", { src: button.dataset.js }),
      ]);
      // Switched off since this page was opened: the button goes, as it would on the next page.
      if (!html) { button.remove(); return; }
      button.removeEventListener("click", firstOpen);
      root.panelAssistant.mount({ button, html, customer, section });
    } catch (error) {
      button.setAttribute("aria-label", "دستیار باز نشد؛ دوباره بزنید");
    } finally {
      button.removeAttribute("aria-busy");
    }
  }

  button.addEventListener("click", firstOpen);
})(typeof window !== "undefined" ? window : globalThis);
