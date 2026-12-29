/* A switch or a choice on a settings page is saved the moment it changes, with a way back (DESIGN_SYSTEM.md §6-2).
   The form is sent in the background as it was last saved plus that one change, so text that is still being typed is
   not saved by it. The save button of the form shows only while something typed is waiting for it. */
(function (root) {
  "use strict";

  // Longer than the short «saved» notes: there is something to press on it.
  var UNDO_MS = 6000;
  var WAIT_MS = 20000;
  var TEXT = {
    saved: "ذخیره شد",
    undone: "برگشت به قبل",
    refused: "ذخیره نشد؛ دوباره تلاش کنید.",
    unknown: "معلوم نیست ذخیره شد یا نه؛ صفحه را تازه کنید.",
  };

  /** The saved entries with the values of one field replaced. */
  function withField(saved, name, values) {
    return saved
      .filter(function (entry) { return entry[0] !== name; })
      .concat(values.map(function (value) { return [name, value]; }));
  }

  function valuesOf(entries, name) {
    return entries.filter(function (entry) { return entry[0] === name; }).map(function (entry) { return entry[1]; });
  }

  /** The names, instant fields aside, whose value has moved away from what is saved. */
  function typedNames(saved, now, instantNames) {
    function key(entries, name) {
      return JSON.stringify(valuesOf(entries, name).map(function (value) { return typeof value === "string" ? value : value.name + value.size; }));
    }
    var names = saved.concat(now).map(function (entry) { return entry[0]; });
    return names.filter(function (name, index) {
      return names.indexOf(name) === index && name !== "csrf_token" && instantNames.indexOf(name) === -1 && key(saved, name) !== key(now, name);
    });
  }

  /** «ok», «err» or null (the server did not say) for the page the save came back with. */
  function answerOf(url, errorText) {
    var params = new URL(url, "http://panel.invalid").searchParams;
    if (params.has("err") || params.has("error") || errorText) return "err";
    return params.has("ok") || params.has("saved") ? "ok" : null;
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { withField: withField, valuesOf: valuesOf, typedNames: typedNames, answerOf: answerOf };
    return;
  }

  var doc = root.document;
  var toastTimer = 0;
  var savers = new WeakMap();

  function toast(message, tone, undo) {
    doc.querySelectorAll(".save-toast").forEach(function (old) { old.remove(); });
    root.clearTimeout(toastTimer);
    var box = doc.createElement("div");
    box.className = "save-toast";
    box.dataset.tone = tone;
    box.setAttribute("role", tone === "err" ? "alert" : "status");
    var text = doc.createElement("span");
    text.textContent = message;
    box.appendChild(text);
    if (tone !== "err" && root.panelFlashIcon) box.appendChild(root.panelFlashIcon("ok"));
    var button = doc.createElement("button");
    button.type = "button";
    button.textContent = undo ? "برگردان" : "باشه";
    button.addEventListener("click", function () { box.remove(); if (undo) undo(); });
    if (undo || tone === "err") box.appendChild(button);
    doc.body.appendChild(box);
    if (tone === "err") return;
    // It stays while the pointer or the focus is on it.
    toastTimer = root.setTimeout(function leave() {
      if (box.matches(":hover, :focus-within")) toastTimer = root.setTimeout(leave, 1000);
      else box.remove();
    }, UNDO_MS);
  }

  /** The panel's own select (panel.js) hands its name to a hidden twin that is sent for it, and keeps it here. */
  function nameOf(field) { return field.name || field.getAttribute("data-ui-select-name") || ""; }

  function isInstant(field) {
    if (!nameOf(field) || field.hasAttribute("data-ui-select-mirror") || field.disabled || field.closest("[data-pay-dest-list], [data-force-channels-list], [data-guides-list]")) return false;
    if (field.matches("[data-save-now]")) return true;
    // A switch that only answers a question about a typed field goes with that field, by the button.
    if (field.closest("[data-save-with-button]")) return false;
    return (field.type === "checkbox" && Boolean(field.closest(".ui-switch"))) || field.type === "select-one" || field.type === "radio";
  }

  var DEPENDENT = "[data-show-when], [data-ds-show-when], [data-pay-settings-for]";

  /** The part of the form that this field opens, whichever of the three marks it carries. */
  function belongsTo(box, field) {
    var card = box.getAttribute("data-pay-settings-for");
    if (card !== null) return "s_" + card === nameOf(field);
    var rule = box.getAttribute("data-show-when") || box.getAttribute("data-ds-show-when") || "";
    var controller = rule.slice(0, rule.lastIndexOf(":"));
    return controller === nameOf(field) || (Boolean(field.id) && controller === "#" + field.id);
  }

  function isUnfilled(input) {
    if (input.matches("[data-pay-dest-json]")) return !input.value || input.value === "[]";
    return /^(text|number|url|tel|email|password|textarea)$/.test(input.type) && !input.value.trim();
  }

  /** Turning this on opened fields that are still empty: they are filled first and saved together, with the button. */
  function opensFields(form, field) {
    return Array.prototype.some.call(form.querySelectorAll(DEPENDENT), function (box) {
      return !box.hidden && belongsTo(box, field) && Array.prototype.some.call(box.querySelectorAll("input, textarea"), isUnfilled);
    });
  }

  /** A switch whose «on» accepts a risk asks with the warning that stands under it, or with its own (data-ask-on). */
  function agree(field) {
    var isOn = field.type === "checkbox" && field.checked;
    var note = isOn && field.closest(".setting-item--risk");
    var warning = note && note.querySelector('[role="note"]');
    var text = isOn && (field.getAttribute("data-ask-on") || (warning && warning.textContent.trim()));
    if (!text || !root.panelConfirm) return Promise.resolve(true);
    return root.panelConfirm({ title: "روشن شود؟", message: text, confirmLabel: "روشن کن", warn: true })
      .then(function (answer) { return Boolean(answer && answer.ok); });
  }

  function show(form, name, values) {
    Array.prototype.forEach.call(form.elements, function (field) {
      if (nameOf(field) !== name || field.hasAttribute("data-ui-select-mirror")) return;
      if (field.type === "checkbox" || field.type === "radio") field.checked = values.indexOf(field.value) !== -1;
      else field.value = values.length ? values[0] : "";
      // The drawn control and the fields that depend on this one follow; ``isTrusted`` tells it from a tap.
      field.dispatchEvent(new CustomEvent("change", { bubbles: true, detail: { fromSave: true } }));
    });
  }

  function errorIn(html) {
    var page = new DOMParser().parseFromString(html, "text/html");
    var flash = page.querySelector(".main-body > .flash.err");
    return flash ? flash.textContent.trim() : "";
  }

  function post(form, entries) {
    var body = new FormData();
    // Files are never sent in the background.
    entries.forEach(function (entry) { if (entry[0] !== "csrf_token" && typeof entry[1] === "string") body.append(entry[0], entry[1]); });
    if (root.panelEnsureCsrfField) root.panelEnsureCsrfField(form);
    body.append("csrf_token", (form.elements.csrf_token || {}).value || "");
    var abort = new AbortController();
    var timer = root.setTimeout(function () { abort.abort(); }, WAIT_MS);
    return root.fetch(form.getAttribute("action") || root.location.href, {
      method: "POST", body: body, credentials: "same-origin", signal: abort.signal,
      headers: { Accept: "text/html" },
    }).then(function (response) {
      if (new URL(response.url).pathname === "/login") { root.location.assign(response.url); return { answer: "gone" }; }
      return response.text().then(function (html) {
        var message = errorIn(html);
        if (!response.ok) return { answer: response.status < 500 ? "err" : null, message: message };
        return { answer: answerOf(response.url, message), message: message };
      });
    }).catch(function () { return { answer: null }; }).finally(function () { root.clearTimeout(timer); });
  }

  function attach(form) {
    var bars = Array.from(form.querySelectorAll(form.querySelector(".sticky-actions") ? ".sticky-actions" : ".actions"));
    var fields = Array.prototype.filter.call(form.elements, isInstant);
    // Without a button only a form whose every field is saved by its tap is taken; elsewhere it means «may not save».
    if (!bars.length && form.dataset.autosave !== "tap") return;
    var names = fields.map(nameOf);
    var saved = null;
    var queue = Promise.resolve();
    var waiting = [];
    // On their way to the server: no button is asked for them.
    var underway = [];

    function now() { return Array.from(new FormData(form).entries()); }
    // Taken at the first touch: a script may still be filling the fields when the page opens.
    function remember() { if (!saved) saved = now(); }
    /** Each button shows while something in its own part of the form waits for it. */
    function place() {
      var pending = saved ? waiting.concat(typedNames(saved, now(), names.concat(underway))) : [];
      bars.forEach(function (bar) {
        var part = (bars.length > 1 && bar.closest(".ds-sec")) || form;
        bar.hidden = !Array.prototype.some.call(form.elements, function (field) {
          return pending.indexOf(nameOf(field)) !== -1 && part.contains(field);
        });
      });
    }

    /** ``quiet``: the caller shows a refusal itself, and keeps what was typed. */
    function save(name, values, canUndo, quiet) {
      underway.push(name);
      queue = queue.then(function () {
        var before = valuesOf(saved, name);
        return post(form, withField(saved, name, values)).then(function (result) {
          if (result.answer === "gone") return result;
          if (result.answer === "ok") {
            saved = withField(saved, name, values);
            form.dispatchEvent(new CustomEvent("panel:setting-saved", { detail: { name: name, values: values } }));
            toast(canUndo ? TEXT.saved : TEXT.undone, "ok", canUndo && function () { save(name, before, false); show(form, name, before); });
          } else if (quiet) {
            return result;
          } else if (result.answer === "err") {
            show(form, name, before);
            toast(result.message || TEXT.refused, "err");
          } else {
            toast(TEXT.unknown, "err");
          }
          return result;
        });
      }).finally(function () {
        underway.splice(underway.indexOf(name), 1);
        place();
      });
      return queue;
    }

    ["pointerdown", "keydown", "focusin"].forEach(function (type) { form.addEventListener(type, remember, true); });
    form.addEventListener("input", place);
    form.addEventListener("change", function (event) {
      remember();
      var field = event.target;
      if ((event.detail && event.detail.fromSave) || !isInstant(field)) { place(); return; }
      // After the listeners that show or hide the fields of this one (settings-show-when.js).
      root.setTimeout(function () {
        var name = nameOf(field), values = valuesOf(now(), name);
        waiting = waiting.filter(function (other) { return other !== name; });
        if (values.join("\n") === valuesOf(saved, name).join("\n")) { place(); return; }
        if (opensFields(form, field)) { waiting.push(name); place(); return; }
        agree(field).then(function (yes) {
          if (yes) save(name, values, true);
          else show(form, name, valuesOf(saved, name));
        });
        place();
      }, 0);
    });
    place();
    savers.set(form, {
      save: function (name, values) { remember(); return save(name, values, true, true); },
      put: function (name, value) { remember(); var done = save(name, [value], true); show(form, name, [value]); return done; },
    });
  }

  // A long text is edited in a window of its own and saved by the same way (settings-text-rows.js).
  root.panelAutosave = {
    unknownText: TEXT.unknown,
    canSave: function (form) { return savers.has(form); },
    save: function (form, name, values) { return savers.get(form).save(name, values); },
    // A value chosen for the field and not typed in it («پیش‌فرض», settings-defaults.js): saved at once, like a switch.
    put: function (form, name, value) { return savers.get(form).put(name, value); },
  };

  function attachWithin(scope) {
    scope.querySelectorAll("form[data-autosave]").forEach(function (form) { if (!savers.has(form)) attach(form); });
  }
  attachWithin(doc);
  // A window whose body came later (edit-window.js).
  doc.addEventListener("panel:dom-ready", function (event) { attachWithin((event.detail && event.detail.root) || doc); });
})(typeof window !== "undefined" ? window : globalThis);
