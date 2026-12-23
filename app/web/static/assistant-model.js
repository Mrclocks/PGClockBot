/* «افزودن مدل»: lists the models a key may use, then tests and saves the chosen one without leaving the page,
   so a refused key keeps everything that was typed. */
(function () {
  "use strict";

  const form = document.querySelector("[data-assistant-model]");
  if (!form) return;
  const errorBox = form.querySelector("[data-assistant-error]");
  const countLine = form.querySelector("[data-assistant-count]");
  const listButton = form.querySelector("[data-assistant-list]");
  const saveButton = form.querySelector("[data-assistant-save]");
  const picker = form.querySelector("[data-assistant-pick]");
  const names = form.querySelector("[data-assistant-names]");
  const typed = form.querySelector("[data-assistant-typed]");
  const nameField = form.elements.model_name;
  // The last choice of the list: shows the text field for a name the service does not list.
  const TYPE_IT = "";
  const FAILED = "ارتباط با پنل قطع شد؛ دوباره امتحان کنید.";

  function showError(text) {
    errorBox.textContent = text || "";
    errorBox.hidden = !text;
  }

  async function send(path) {
    const body = Object.fromEntries(new FormData(form));
    const token = body.csrf_token;
    delete body.csrf_token;
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": token },
      body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || FAILED);
    return data;
  }

  async function run(button, path, done) {
    showError("");
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    try {
      done(await send(path));
    } catch (error) {
      showError(error instanceof SyntaxError || error instanceof TypeError ? FAILED : error.message);
    } finally {
      button.disabled = false;
      button.removeAttribute("aria-busy");
    }
  }

  listButton.addEventListener("click", () => run(listButton, "/settings/assistant/models/list", (data) => {
    const options = data.models.map((name) => new Option(name, name));
    names.replaceChildren(...options, new Option("نوشتن نام مدل…", TYPE_IT));
    picker.hidden = !data.models.length;
    if (data.models.includes(nameField.value)) names.value = nameField.value;
    showChosen();
    countLine.textContent = data.models.length ? "فهرست آماده است." : "این سرویس فهرستی نداد؛ نام مدل را بنویسید.";
    names.dispatchEvent(new Event("change", { bubbles: true }));
  }));

  /** The list fills the name; only «نوشتن نام مدل…» leaves it to the person. */
  function showChosen() {
    const fromList = !picker.hidden && names.value !== TYPE_IT;
    typed.hidden = fromList;
    if (fromList) nameField.value = names.value;
  }
  names.addEventListener("change", showChosen);
  // Another service or key has another list.
  form.elements.provider.addEventListener("change", () => {
    if (!picker.hidden) nameField.value = "";
    picker.hidden = true;
    showChosen();
  });

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    countLine.textContent = "در حال تست مدل… صفحه را نبندید.";
    run(saveButton, "/settings/assistant/models", (data) => window.location.assign(data.redirect));
  });
})();
