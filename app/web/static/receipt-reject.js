/* Opens the shared «رد رسید» dialog for one row and shows what the customer will read; textContent only. */
(function () {
  "use strict";
  const MODAL_ID = "modal-receipt-reject";
  const modal = document.getElementById(MODAL_ID);
  const form = document.getElementById("receipt-reject-form");
  const select = document.getElementById("receipt-reject-reason");
  if (!modal || !form || !select) return;
  const part = (name) => modal.querySelector(`[data-reject-${name}]`);

  function showReason() {
    const option = select.selectedOptions[0];
    const text = (option && option.dataset.customerText) || "";
    part("text").textContent = text;
    part("preview").hidden = !text;
    part("serious").hidden = !(option && option.dataset.serious);
    if (select.value) part("missing").hidden = true;
  }

  function open(button) {
    form.setAttribute("action", button.getAttribute("data-receipt-reject-open"));
    form.reset();
    // Puts the chips back to «nothing chosen» too: panel-ds.js follows the select's change event.
    select.dispatchEvent(new Event("change", { bubbles: true }));
    part("summary").textContent = button.getAttribute("data-reject-label") || "";
    part("missing").hidden = true;
    if (window.openModal) window.openModal(MODAL_ID, { from: button });
  }

  select.addEventListener("change", showReason);
  form.addEventListener("submit", (event) => {
    if (select.value) return;
    event.preventDefault();
    part("missing").hidden = false;
  });
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-receipt-reject-open]");
    if (!button) return;
    event.preventDefault();
    open(button);
  });
})();
