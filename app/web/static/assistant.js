/* The assistant's window: opening and closing, sending a message, a new chat. Answers arrive as HTML the server
   rendered and escaped; what the person typed is inserted as text. */
(function (root) {
  "use strict";

  const OPEN_CLASS = "asst-open";
  const PHONE = "(max-width: 900px)";
  const FAILED = "ارتباط با پنل قطع شد؛ دوباره بفرستید.";

  /** Height of the part of the page frame the keyboard covers, from the visible area's size and place. */
  function keyboardInset(innerHeight, viewHeight, viewTop) {
    return Math.max(0, Math.round(innerHeight - viewHeight - viewTop));
  }

  /** What may be sent: trimmed, not empty, and only while no answer is on its way. */
  function sendable(text, busy) {
    const clean = String(text == null ? "" : text).trim();
    return busy ? "" : clean;
  }

  function mount({ button, html, customer }) {
    const doc = root.document;
    const page = doc.documentElement;
    button.insertAdjacentHTML("beforebegin", html);
    const win = doc.getElementById("assistant-window");
    const find = (name) => win.querySelector(`[data-assistant-${name}]`);
    const [log, lines, hello, input, send, status] = ["log", "lines", "hello", "input", "send", "status"].map(find);
    let chatKey = win.dataset.chatKey;
    let busy = false;

    const isOpen = () => page.classList.contains(OPEN_CLASS);
    const toEnd = () => { log.scrollTop = log.scrollHeight; };

    function setOpen(open) {
      page.classList.toggle(OPEN_CLASS, open);
      win.inert = !open;
      button.setAttribute("aria-expanded", String(open));
      button.setAttribute("aria-label", open ? "بستن دستیار" : "باز کردن دستیار هوشمند");
      showBusy();
      if (!open) { button.focus({ preventScroll: true }); return; }
      toEnd();
      // On a phone focus would raise the keyboard over a window nobody has read yet.
      if (!root.matchMedia(PHONE).matches) input.focus({ preventScroll: true });
    }

    function showBusy() {
      send.disabled = busy;
      status.textContent = busy ? "در حال کار" : status.dataset.idle;
      button.toggleAttribute("aria-busy", false);
      if (busy && !isOpen()) button.setAttribute("aria-busy", "true");
    }

    function bubble(className, text) {
      const el = doc.createElement("div");
      el.className = `asst-msg ${className}`;
      el.textContent = text;
      lines.appendChild(el);
      toEnd();
      return el;
    }

    async function request(text) {
      const token = doc.querySelector('meta[name="csrf-token"]');
      const response = await fetch("/assistant/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": token ? token.content : "" },
        body: JSON.stringify({ text, chat_key: chatKey, customer }),
      });
      if (!response.ok || response.redirected) throw new Error("ask");
      return response.json();
    }

    async function ask(raw) {
      const text = sendable(raw, busy);
      if (!text) return;
      busy = true;
      hello.hidden = true;
      input.value = "";
      bubble("asst-me", text);
      const waiting = bubble("asst-ai asst-typing", "");
      waiting.setAttribute("aria-label", "در حال فکر کردن");
      showBusy();
      const started = chatKey;
      try {
        const answer = await request(text);
        // A new chat was started meanwhile: the answer belongs to the old one, which keeps it.
        if (started !== chatKey) return;
        chatKey = answer.chat_key;
        waiting.insertAdjacentHTML("beforebegin", answer.html);
      } catch (error) {
        if (waiting.isConnected) bubble("asst-ai asst-problem", FAILED);
        if (!input.value) input.value = text;
      } finally {
        waiting.remove();
        busy = false;
        showBusy();
        toEnd();
      }
    }

    function newChat() {
      if (busy) return;
      chatKey = "";
      lines.replaceChildren();
      hello.hidden = false;
      input.focus({ preventScroll: true });
    }

    button.addEventListener("click", () => setOpen(!isOpen()));
    doc.querySelector(".asst-dim").addEventListener("click", () => setOpen(false));
    find("new").addEventListener("click", newChat);
    send.addEventListener("click", () => ask(input.value));
    find("chips").addEventListener("click", (event) => {
      const chip = event.target.closest(".asst-chip");
      if (chip) ask(chip.textContent);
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
        if (isOpen()) win.style.setProperty("--asst-kb", `${keyboardInset(root.innerHeight, view.height, view.offsetTop)}px`);
      };
      view.addEventListener("resize", place);
      view.addEventListener("scroll", place);
    }
    void win.offsetWidth; // the closed state is laid out first, so the first opening moves too
    setOpen(true);
  }

  const api = { keyboardInset, sendable, mount };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.panelAssistant = api;
})(typeof window !== "undefined" ? window : globalThis);
