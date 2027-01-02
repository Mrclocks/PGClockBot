/* Writing a message text (DESIGN_SYSTEM.md §6-10): a bar of Telegram's formats over every textarea[data-msg-editor], and under
   it the real preview with sample values, a test send to the sender's own account, and the shop's ready texts.
   data-msg-editor says which text it is: a setting's key, or «staff_message» for a message to customers, which alone
   has ready texts. data-msg-beside: the page already shows the preview beside the text. */
(function (root) {
  "use strict";

  const STAFF_MESSAGE = "staff_message";
  const TEXTS_URL = "/message-texts";
  const SNIPPET = 80;
  const OFFLINE = "انجام نشد؛ اتصال را بررسی کنید.";
  const SHORTCUTS = { b: "bold", k: "link" };

  /** Put a ready text where the cursor is; an empty field takes it whole. */
  function insert(value, start, end, text) {
    if (!value.trim()) return { value: text, caret: text.length };
    return { value: value.slice(0, start) + text + value.slice(end), caret: start + text.length };
  }

  /** The line under a request: its message, or a safe sentence when the answer has none. */
  function outcome(ok, data) {
    const text = (data && (ok ? data.message : data.error)) || "";
    return text ? { ok, text } : { ok: false, text: OFFLINE };
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { insert, outcome };
    return;
  }

  const doc = root.document;
  const template = doc.querySelector("[data-msg-bar-template]");
  const html = root.MessageHtml;
  if (!template || !html) return;
  const samplesFrom = doc.getElementById("template-variable-samples");
  const samples = samplesFrom ? JSON.parse(samplesFrom.textContent) : {};
  const look = doc.getElementById("modal-msg-look");
  const texts = doc.getElementById("modal-msg-texts");
  let current = null;
  let fields = 0;

  async function ask(url, fields) {
    const options = { headers: { Accept: "application/json" }, credentials: "same-origin" };
    if (fields) {
      const body = new FormData();
      Object.entries(fields).forEach(([name, value]) => body.append(name, value));
      const token = doc.querySelector('meta[name="csrf-token"]');
      options.method = "POST";
      options.body = body;
      options.headers["X-CSRF-Token"] = token ? token.content : "";
    }
    try {
      const response = await fetch(url, options);
      return { ok: response.ok, data: await response.json() };
    } catch (_err) {
      return { ok: false, data: null };
    }
  }

  function say(line, result) {
    line.classList.toggle("is-ok", Boolean(result && result.ok));
    line.classList.toggle("is-error", Boolean(result && !result.ok));
    line.textContent = result ? result.text : "";
  }

  /** Change the field as if it was typed, so undo and every listener of the page keep working. */
  function write(field, value, start, end) {
    if (field.maxLength > 0 && value.length > field.maxLength) return false;
    const scroll = field.scrollTop;
    field.focus({ preventScroll: true });
    field.select();
    if (!doc.execCommand("insertText", false, value) || field.value !== value) {
      field.value = value;
      field.dispatchEvent(new Event("input", { bubbles: true }));
    }
    field.setSelectionRange(start, end);
    field.scrollTop = scroll;
    return true;
  }

  function format(field, kind) {
    const next = html.toggle(field.value, field.selectionStart, field.selectionEnd, kind);
    write(field, next.value, next.start, next.end);
  }

  // What is sent when the field is empty: the text the product ships with.
  const textOf = (field) => field.value.trim() || field.getAttribute("data-shipped") || "";

  /** The chat bubble of the preview window; made when it opens, so a settings page itself holds no preview. */
  function bubble() {
    const [frame, body, line] = ["div", "div", "p"].map((tag) => doc.createElement(tag));
    frame.className = "tg-preview";
    body.className = "tg-bubble";
    line.className = "tg-text";
    line.dir = "auto";
    body.append(line);
    frame.append(body);
    look.querySelector("[data-msg-look]").replaceChildren(frame);
    return line;
  }

  function openLook(button) {
    const box = bubble();
    const filled = html.draw(box, textOf(current), samples);
    if (!filled) box.textContent = "متن خالی است.";
    box.classList.toggle("is-empty", !filled);
    look.querySelector("[data-msg-look-send]").disabled = !filled;
    say(look.querySelector("[data-msg-look-status]"), null);
    root.openModal("modal-msg-look", { from: button });
  }

  async function sendTest(button) {
    const line = look.querySelector("[data-msg-look-status]");
    button.disabled = true;
    say(line, null);
    line.textContent = "در حال ارسال…";
    const answer = await ask(TEXTS_URL + "/test", { key: current.dataset.msgEditor, text: textOf(current) });
    say(line, outcome(answer.ok, answer.data));
    button.disabled = false;
  }

  function textRow(item) {
    const row = texts.querySelector("[data-msg-texts-row]").content.firstElementChild.cloneNode(true);
    row.querySelector("strong").textContent = item.name;
    row.querySelector("small").textContent = html.plainText(item.text, samples).replace(/\s+/g, " ").slice(0, SNIPPET);
    row.querySelector("[data-msg-text-pick]").addEventListener("click", () => pick(item));
    const remove = row.querySelector("[data-msg-text-delete]");
    remove.setAttribute("aria-label", "حذف متن " + item.name);
    remove.addEventListener("click", () => removeText(item));
    return row;
  }

  async function loadTexts() {
    const state = texts.querySelector("[data-msg-texts-state]");
    const list = texts.querySelector("[data-msg-texts]");
    const answer = await ask(TEXTS_URL);
    const items = answer.ok && answer.data ? answer.data.items : [];
    list.replaceChildren(...items.map(textRow));
    state.textContent = answer.ok ? "هنوز متنی ذخیره نشده." : OFFLINE;
    state.hidden = answer.ok && items.length > 0;
  }

  function openTexts(button) {
    const state = texts.querySelector("[data-msg-texts-state]");
    texts.querySelector("[data-msg-texts]").replaceChildren();
    texts.querySelector("[data-msg-texts-name]").value = "";
    texts.querySelector("[data-msg-texts-save]").disabled = !current.value.trim();
    state.hidden = false;
    state.textContent = "در حال بارگذاری…";
    say(texts.querySelector("[data-msg-texts-status]"), null);
    root.openModal("modal-msg-texts", { from: button });
    loadTexts();
  }

  function pick(item) {
    const field = current;
    const next = insert(field.value, field.selectionStart, field.selectionEnd, item.text);
    if (field.maxLength > 0 && next.value.length > field.maxLength) {
      say(texts.querySelector("[data-msg-texts-status]"), { ok: false, text: "با این متن، پیام از حد مجاز بلندتر می‌شود." });
      return;
    }
    texts.querySelector("[data-modal-close]").click();
    write(field, next.value, next.caret, next.caret);
  }

  async function removeText(item) {
    const answer = await root.panelConfirm({
      title: "حذف متن", message: "متن «" + item.name + "» حذف شود؟ پیام‌های فرستاده‌شده تغییری نمی‌کنند.",
      danger: true, confirmLabel: "حذف",
    });
    if (!answer || !answer.ok) return;
    const result = await ask(TEXTS_URL + "/" + item.id + "/delete", {});
    if (!result.ok) say(texts.querySelector("[data-msg-texts-status]"), outcome(false, result.data));
    loadTexts();
  }

  async function saveText(button) {
    const line = texts.querySelector("[data-msg-texts-status]");
    const name = texts.querySelector("[data-msg-texts-name]");
    if (!name.value.trim()) {
      say(line, { ok: false, text: "یک نام بنویسید." });
      name.focus();
      return;
    }
    button.disabled = true;
    const answer = await ask(TEXTS_URL, { name: name.value, text: current.value });
    say(line, answer.ok ? { ok: true, text: "ذخیره شد." } : outcome(false, answer.data));
    button.disabled = false;
    if (answer.ok) {
      name.value = "";
      loadTexts();
    }
  }

  /** A label answers a touch for its first control. That would be the bar's first button, which then blinked with the
      field and put its tag in the text when the label was touched; the label is for the field. */
  function claimLabel(label, field) {
    if (!field.id) {
      fields += 1;
      field.id = "msg-field-" + fields;
    }
    label.htmlFor = field.id;
  }

  function turn(field) {
    field.dir = html.direction(field.value);
  }

  function bind(field) {
    if (field.dataset.msgBound) return;
    field.dataset.msgBound = "1";
    const label = field.closest("label");
    // The buttons join the label; the field keeps the name it had without them.
    if (label && !field.hasAttribute("aria-label") && label.firstChild) {
      field.setAttribute("aria-label", label.firstChild.textContent.replace("*", "").trim());
    }
    if (label) claimLabel(label, field);
    turn(field);
    ["input", "focus"].forEach((name) => field.addEventListener(name, () => turn(field)));
    const [bar, tools] = template.content.cloneNode(true).children;
    if (field.dataset.msgEditor !== STAFF_MESSAGE) tools.querySelector('[data-msg-open="texts"]').remove();
    if (field.hasAttribute("data-msg-beside")) tools.querySelector('[data-msg-open="preview"]').remove();
    field.before(bar);
    field.after(tools);
    // The field keeps its cursor and the phone its keyboard while the bar is pressed.
    bar.addEventListener("pointerdown", (event) => event.preventDefault());
    bar.addEventListener("click", (event) => {
      const button = event.target.closest("[data-msg-tag]");
      if (button) format(field, button.getAttribute("data-msg-tag"));
    });
    tools.addEventListener("click", (event) => {
      const button = event.target.closest("[data-msg-open]");
      if (!button) return;
      current = field;
      if (button.getAttribute("data-msg-open") === "preview") openLook(button);
      else openTexts(button);
    });
    field.addEventListener("keydown", (event) => {
      const kind = (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey ? SHORTCUTS[event.key.toLowerCase()] : "";
      if (!kind) return;
      event.preventDefault();
      format(field, kind);
    });
  }

  function bindAll(scope) {
    scope.querySelectorAll("textarea[data-msg-editor]").forEach(bind);
  }

  look.querySelector("[data-msg-look-send]").addEventListener("click", (event) => sendTest(event.currentTarget));
  texts.querySelector("[data-msg-texts-save]").addEventListener("click", (event) => saveText(event.currentTarget));
  // Enter in the name field saves the text; it is no form of its own.
  texts.querySelector("[data-msg-texts-name]").addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault();
    saveText(texts.querySelector("[data-msg-texts-save]"));
  });
  bindAll(doc);
  doc.addEventListener("panel:dom-ready", (event) => bindAll((event.detail && event.detail.root) || doc));
})(typeof window !== "undefined" ? window : globalThis);
