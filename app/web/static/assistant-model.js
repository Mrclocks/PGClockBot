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
  const names = document.getElementById("assistant-models");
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
    names.replaceChildren(...data.models.map((name) => {
      const option = document.createElement("option");
      option.value = name;
      return option;
    }));
    countLine.textContent = data.models.length ? "فهرست آماده است؛ در کادر بالا انتخاب کنید." : "این سرویس فهرستی نداد؛ نام مدل را بنویسید.";
    form.elements.model_name.focus();
  }));

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    countLine.textContent = "در حال تست مدل… صفحه را نبندید.";
    run(saveButton, "/settings/assistant/models", (data) => window.location.assign(data.redirect));
  });
})();
