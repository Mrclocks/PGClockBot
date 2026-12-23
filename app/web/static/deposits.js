/* «بررسی و ثبت واریز»: fills the empty fields from a pasted receipt text, takes a pasted picture as the receipt photo,
   and asks the server for the verdict after each change (debounced; the latest answer wins). The server checks again
   when the form is sent, so the page also works without this file. */
(function (root) {
  "use strict";

  const DEBOUNCE_MS = 450;
  const FACTS = ["amount", "tracking_number", "card_last4", "paid_on"];
  const WATCHED = FACTS.concat(["photo"]);

  /** The facts to write: only into fields that are empty or that an earlier paste filled. */
  function factsToFill(facts, current, filled) {
    const changes = {};
    FACTS.forEach(function (name) {
      const value = String((facts && facts[name]) || "");
      const now = String(current[name] || "").trim();
      if (value && value !== now && (!now || now === filled[name])) changes[name] = value;
    });
    return changes;
  }

  /** The line under the text field after reading it. */
  function readNote(facts) {
    const count = FACTS.filter(function (name) { return facts && facts[name]; }).length;
    return count ? "فیلدها از متن پر شد؛ با رسید مقایسه کنید." : "از این متن چیزی خوانده نشد؛ فیلدها را دستی پر کنید.";
  }

  /** The first picture in a paste, or null. */
  function pastedImage(clipboard) {
    const files = Array.prototype.slice.call((clipboard && clipboard.files) || []);
    return files.filter(function (file) { return /^image\/(jpeg|png|webp)$/.test(file.type); })[0] || null;
  }

  function start(doc) {
    const form = doc.getElementById("deposit-form");
    const verdict = doc.getElementById("deposit-verdict");
    if (!form || !verdict) return;
    const note = form.querySelector("[data-deposit-read]");
    const filled = {};
    let readTimer = 0;
    let checkTimer = 0;
    let latestCheck = 0;
    let latestRead = 0;

    function post(url, body) {
      return root.fetch(url, { method: "POST", body: body, credentials: "same-origin" }).then(function (answer) {
        if (!answer.ok) throw new Error("status " + answer.status);
        return answer;
      });
    }

    function check() {
      const turn = ++latestCheck;
      const body = new root.FormData();
      body.append("csrf_token", form.elements.csrf_token.value);
      FACTS.forEach(function (name) { body.append(name, form.elements[name].value); });
      const photo = form.elements.photo.files[0];
      if (photo) body.append("photo", photo);
      verdict.setAttribute("aria-busy", "true");
      post("/deposits/check", body).then(function (answer) { return answer.text(); }).then(function (html) {
        if (turn !== latestCheck) return;
        const typed = form.elements.reuse_reason ? form.elements.reuse_reason.value : "";
        verdict.innerHTML = html; // a fragment this panel rendered and escaped
        if (form.elements.reuse_reason) form.elements.reuse_reason.value = typed;
      }).catch(function () {
        if (turn !== latestCheck) return;
        verdict.textContent = "بررسی انجام نشد؛ هنگام ثبت دوباره بررسی می‌شود.";
      }).then(function () {
        if (turn === latestCheck) verdict.removeAttribute("aria-busy");
      });
    }

    function checkSoon() {
      root.clearTimeout(checkTimer);
      checkTimer = root.setTimeout(check, DEBOUNCE_MS);
    }

    function read() {
      const text = form.elements.text.value;
      const turn = ++latestRead;
      if (!text.trim()) return;
      const body = new root.FormData();
      body.append("csrf_token", form.elements.csrf_token.value);
      body.append("text", text);
      post("/deposits/read", body).then(function (answer) { return answer.json(); }).then(function (facts) {
        if (turn !== latestRead) return;
        const current = {};
        FACTS.forEach(function (name) { current[name] = form.elements[name].value; });
        const changes = factsToFill(facts, current, filled);
        Object.keys(changes).forEach(function (name) { form.elements[name].value = filled[name] = changes[name]; });
        note.textContent = readNote(facts);
        if (Object.keys(changes).length) checkSoon();
      }).catch(function () {
        if (turn === latestRead) note.textContent = "خواندن متن انجام نشد؛ فیلدها را دستی پر کنید.";
      });
    }

    form.addEventListener("input", function (event) {
      if (event.target.name === "text") {
        root.clearTimeout(readTimer);
        readTimer = root.setTimeout(read, DEBOUNCE_MS);
      } else if (WATCHED.indexOf(event.target.name) >= 0) checkSoon();
    });
    form.addEventListener("paste", function (event) {
      const image = pastedImage(event.clipboardData);
      if (!image || !root.DataTransfer) return;
      event.preventDefault();
      const box = new root.DataTransfer();
      box.items.add(image);
      form.elements.photo.files = box.files;
      form.elements.photo.dispatchEvent(new root.Event("change", { bubbles: true }));
      checkSoon();
    });
  }

  const api = { factsToFill: factsToFill, readNote: readNote, pastedImage: pastedImage };
  if (typeof module === "object" && module.exports) module.exports = api;
  else start(root.document);
})(typeof window !== "undefined" ? window : globalThis);
