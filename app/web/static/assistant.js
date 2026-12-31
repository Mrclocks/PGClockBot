/* The assistant's window: opening and closing, sending a message, confirming a prepared change, a new chat. Answers arrive as HTML the server
   rendered and escaped; what the person typed is inserted as text. */
(function (root) {
  "use strict";

  const OPEN_CLASS = "asst-open";
  const EDGE_ROOM = 8;
  const PHONE = "(max-width: 900px)";
  const UNSURE = "ارتباط با پنل قطع شد؛ صفحه را تازه کنید تا ببینید انجام شده یا نه.";
  const FAILED = "ارتباط با پنل قطع شد؛ دوباره بفرستید.";

  /** Height of the part of the page frame the keyboard covers, from the visible area's size and place. */
  function keyboardInset(innerHeight, viewHeight, viewTop) {
    return Math.max(0, Math.round(innerHeight - viewHeight - viewTop));
  }

  /** Whether the suggestions step aside: nobody has asked yet, an answer is on its way, or a message is being written. */
  function chipsFolded({ started, busy, text }) {
    return !started || busy || String(text || "").trim() !== "";
  }

  /** What may be sent: trimmed, not empty, and only while no answer is on its way. */
  function sendable(text, busy) {
    const clean = String(text == null ? "" : text).trim();
    return busy ? "" : clean;
  }

  function mount({ button, html, customer, section }) {
    const doc = root.document;
    const page = doc.documentElement;
    button.insertAdjacentHTML("beforebegin", html);
    const win = doc.getElementById("assistant-window");
    const find = (name) => win.querySelector(`[data-assistant-${name}]`);
    const [log, lines, hello, input, send, status] = ["log", "lines", "hello", "input", "send", "status"].map(find);
    const chips = find("chips");
    let chatKey = win.dataset.chatKey;
    let busy = false;
    let lastQuestion = "";

    function foldChips() {
      chips.hidden = chipsFolded({ started: hello.hidden, busy, text: input.value });
    }

    const isOpen = () => page.classList.contains(OPEN_CLASS);
    const toEnd = () => { log.scrollTop = log.scrollHeight; };

    /** On a phone focus would raise the keyboard over what nobody has read yet. */
    function focusInput() {
      if (!root.matchMedia(PHONE).matches) input.focus({ preventScroll: true });
    }

    /** Show the end of the chat, but never past the question: a long answer is read from its first line. */
    function showAnswerTo(question) {
      const above = question.getBoundingClientRect().top - win.querySelector(".asst-head").getBoundingClientRect().bottom;
      log.scrollTop = Math.min(log.scrollHeight - log.clientHeight, log.scrollTop + above - EDGE_ROOM);
    }

    function setOpen(open) {
      page.classList.toggle(OPEN_CLASS, open);
      if (root.phoneWindows) root.phoneWindows[open ? "opened" : "closed"]();
      win.inert = !open;
      button.setAttribute("aria-expanded", String(open));
      button.setAttribute("aria-label", open ? "بستن دستیار" : "باز کردن دستیار هوشمند");
      showBusy();
      if (!open) { button.focus({ preventScroll: true }); return; }
      if (root.panelWindows) root.panelWindows.opened();
      // A chat goes on from its end; the welcome is read from its first line.
      if (hello.hidden) toEnd(); else log.scrollTop = 0;
      focusInput();
    }

    function showBusy() {
      send.disabled = busy;
      status.textContent = busy ? "در حال کار" : status.dataset.idle;
      button.toggleAttribute("aria-busy", false);
      if (busy && !isOpen()) button.setAttribute("aria-busy", "true");
      foldChips();
    }

    function bubble(className, text) {
      const el = doc.createElement("div");
      el.className = `asst-msg ${className}`;
      el.textContent = text;
      lines.appendChild(el);
      toEnd();
      return el;
    }

    async function post(path, body) {
      const token = doc.querySelector('meta[name="csrf-token"]');
      const response = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": token ? token.content : "" },
        body: JSON.stringify(body),
      });
      if (!response.ok || response.redirected) throw new Error(path);
      return response.json();
    }

    /** New suggestions fit the answer that just arrived; an answer without any keeps the old ones. */
    function showSuggestions(items) {
      if (!items || !items.length) return;
      chips.replaceChildren(...items.map((item) => {
        const chip = doc.createElement("button");
        chip.type = "button";
        chip.className = "asst-chip";
        chip.dataset.ask = item.text;
        chip.textContent = item.label;
        return chip;
      }));
    }

    /** Apply or drop a prepared change; the server answers with its card as it is now. */
    async function decide(row, approve) {
      const buttons = row.querySelectorAll("button");
      buttons.forEach((el) => { el.disabled = true; });
      row.setAttribute("aria-busy", "true");
      try {
        const result = await post("/assistant/change", { id: Number(row.dataset.assistantChange), approve });
        row.insertAdjacentHTML("afterend", result.html);
        row.remove();
        if (result.error) bubble("asst-ai asst-problem", result.error);
      } catch (error) {
        // The change may have gone through; reopening the window shows its real state, a second tap is refused.
        row.removeAttribute("aria-busy");
        buttons.forEach((el) => { el.disabled = false; });
        bubble("asst-ai asst-problem", UNSURE);
      }
    }

    /** A failed message with its «دوباره»; the button sends the same words again. */
    function failed(text) {
      const row = bubble("asst-ai asst-problem", text);
      const again = doc.createElement("button");
      again.type = "button";
      again.className = "asst-tool";
      again.dataset.assistantAgain = "";
      again.textContent = "دوباره";
      row.appendChild(again);
    }

    /** Ask the last question again in place of the pair that failed. */
    function askAgain(problem) {
      if (busy || !lastQuestion) return;
      const question = problem.previousElementSibling;
      if (question && question.classList.contains("asst-me")) question.remove();
      problem.remove();
      if (input.value.trim() === lastQuestion) input.value = "";
      ask(lastQuestion, input.value);
    }

    async function ask(raw, draft = "") {
      const text = sendable(raw, busy);
      if (!text) return;
      busy = true;
      hello.hidden = true;
      lastQuestion = text;
      input.value = draft;
      const question = bubble("asst-me", text);
      const waiting = bubble("asst-ai asst-typing", "");
      waiting.setAttribute("aria-label", "در حال فکر کردن");
      showBusy();
      try {
        const answer = await post("/assistant/ask", { text, chat_key: chatKey, customer, page: section });
        chatKey = answer.chat_key;
        waiting.insertAdjacentHTML("beforebegin", answer.html);
        showSuggestions(answer.suggestions);
      } catch (error) {
        failed(FAILED);
      } finally {
        waiting.remove();
        busy = false;
        showBusy();
        showAnswerTo(question);
      }
    }

    function newChat() {
      if (busy) return;
      chatKey = "";
      lines.replaceChildren();
      hello.hidden = false;
      foldChips();
      log.scrollTop = 0;
      focusInput();
    }

    button.addEventListener("click", () => setOpen(!isOpen()));
    doc.querySelector(".asst-dim").addEventListener("click", () => setOpen(false));
    find("new").addEventListener("click", newChat);
    send.addEventListener("click", () => ask(input.value));
    log.addEventListener("click", (event) => {
      const offered = event.target.closest("[data-ask]");
      if (offered) ask(offered.dataset.ask, input.value);
      const again = event.target.closest("[data-assistant-again]");
      if (again) askAgain(again.closest(".asst-problem"));
    });
    input.addEventListener("input", foldChips);
    lines.addEventListener("click", (event) => {
      const choice = event.target.closest("[data-assistant-decide]");
      if (choice) decide(choice.closest("[data-assistant-change]"), choice.dataset.assistantDecide === "yes");
    });
    input.addEventListener("keydown", (event) => {
      // While an input method is composing, Enter picks a word.
      if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); ask(input.value); }
    });
    doc.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && isOpen() && !doc.querySelector(".ui-modal.open")) setOpen(false);
    });
    const view = root.visualViewport;
    if (view) {
      const place = () => {
        if (!isOpen()) return;
        // iOS pushes the page up under its keyboard: the window follows the part that is still seen, top and bottom.
        win.style.setProperty("--asst-kb", `${keyboardInset(root.innerHeight, view.height, view.offsetTop)}px`);
        win.style.setProperty("--asst-top", `${Math.max(0, Math.round(view.offsetTop))}px`);
      };
      input.addEventListener("focus", place);
      view.addEventListener("resize", place);
      view.addEventListener("scroll", place);
    }
    if (root.panelWindows) root.panelWindows.addLayer({ isOpen, close: () => setOpen(false) });
    void win.offsetWidth; // the closed state is laid out first, so the first opening moves too
    setOpen(true);
  }

  const api = { chipsFolded, keyboardInset, sendable, mount };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.panelAssistant = api;
})(typeof window !== "undefined" ? window : globalThis);
