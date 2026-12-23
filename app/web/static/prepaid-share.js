/* Volume a PAYG representative buys for its sub-representative: the price next to the field, the amount sent with
   the form and the question before it. The server checks the amount again (prepaid_shares.py). */
(function (root) {
  "use strict";

  function wholeNumber(value) {
    const text = String(value === null || value === undefined ? "" : value).trim();
    return /^[0-9]{1,12}$/.test(text) ? Number(text) : 0;
  }

  /** What saving ``gb`` costs: only the gigabytes above ``paid`` are bought. */
  function costOf(gb, terms) {
    const added = Math.max(0, wholeNumber(gb) - terms.paid);
    return { added: added, amount: added * terms.rate };
  }

  function priceText(cost, terms, format) {
    if (!cost.added) return "قیمت هر گیگ " + format(terms.rate) + " تومان · موجودی قابل خرج " + format(terms.balance) + " تومان";
    const text = format(cost.added) + " گیگ = " + format(cost.amount) + " تومان از " + terms.wallet;
    return cost.amount > terms.balance
      ? text + "؛ موجودی قابل خرج " + format(terms.balance) + " تومان است و کافی نیست"
      : text + "؛ همین حالا کم می‌شود و برگشت ندارد";
  }

  function questionText(cost, terms, format) {
    return format(cost.added) + " گیگ، " + format(cost.amount) + " تومان همین حالا از " + terms.wallet +
      " کم می‌شود. این پول برگشت ندارد، حتی اگر حجم فروخته یا مصرف نشود. ادامه می‌دهید؟";
  }

  function termsOf(form) {
    return {
      rate: wholeNumber(form.getAttribute("data-prepaid-rate")),
      paid: wholeNumber(form.getAttribute("data-prepaid-paid")),
      balance: wholeNumber(form.getAttribute("data-prepaid-balance")),
      wallet: form.getAttribute("data-prepaid-wallet") || "کیف پول شما",
    };
  }

  function update(form, format) {
    const terms = termsOf(form);
    const cost = costOf(form.querySelector('[name="gb"]').value, terms);
    const note = form.querySelector("[data-prepaid-note]");
    form.querySelector('[name="expected_amount"]').value = String(cost.amount);
    note.querySelector("[data-prepaid-text]").textContent = priceText(cost, terms, format);
    if (cost.amount > terms.balance) note.setAttribute("data-tone", "danger");
    else note.removeAttribute("data-tone");
    if (cost.added) form.setAttribute("data-confirm", questionText(cost, terms, format));
    else form.removeAttribute("data-confirm");
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { costOf: costOf, priceText: priceText, questionText: questionText, update: update };
    return;
  }
  // The forms arrive as modal fragments, so the listener stays on the document.
  root.document.addEventListener("input", function (event) {
    const field = event.target;
    const form = field && field.name === "gb" && field.closest ? field.closest("form[data-prepaid-rate]") : null;
    if (form) update(form, root.PanelNumbers.formatInt);
  });
})(typeof window !== "undefined" ? window : this);
