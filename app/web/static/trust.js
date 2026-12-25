/* Opens the shared «برگرداندن اثر» dialog for one trust event; fills it with textContent only. */
(function () {
  "use strict";
  const modal = document.getElementById("modal-trust-reverse");
  const form = document.getElementById("trust-reverse-form");
  if (!modal || !form) return;
  const summary = modal.querySelector("[data-trust-reverse-summary]");

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-trust-reverse-open]");
    if (!button) return;
    event.preventDefault();
    form.reset();
    form.setAttribute("action", button.getAttribute("data-trust-reverse-open"));
    summary.textContent = button.getAttribute("data-trust-summary") || "";
    window.openModal("modal-trust-reverse", { from: button });
  });
})();
