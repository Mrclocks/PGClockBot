const assert = require("assert");
const ds = require("../app/web/static/panel-ds.js");

// Minimal stand-ins for the field, its «نامحدود» button and the wrapper; the module only
// reads and writes value, readOnly, aria-pressed and the is-unlimited class.
function control({ value, attrs = {}, zeroIsUnlimited = false }) {
  const input = {
    value,
    readOnly: false,
    dataset: {},
    focused: false,
    closest: (sel) => (sel === ".form-field" ? field : wrap),
    dispatchEvent() {},
    focus() { this.focused = true; },
  };
  const classes = new Set();
  const wrap = { classList: { toggle(name, on) { if (on) classes.add(name); else classes.delete(name); } } };
  const attributes = { "aria-pressed": "false", "data-ds-unlimited": "#field", "data-ds-empty-is-unlimited": "", ...attrs };
  if (zeroIsUnlimited) delete attributes["data-ds-empty-is-unlimited"];
  const button = {
    closest: () => ({ querySelector: () => input }),
    getAttribute: (name) => (name in attributes ? attributes[name] : null),
    hasAttribute: (name) => name in attributes,
    setAttribute: (name, v) => { attributes[name] = v; },
  };
  const field = { querySelector: () => input, querySelectorAll: () => [button] };
  return { input, button, pressed: () => attributes["aria-pressed"], showsUnlimited: () => classes.has("is-unlimited") };
}

// Switching «نامحدود» off on a field that was empty gives it a number, so the field unlocks.
const empty = control({ value: "", attrs: { "data-ds-default": "50" } });
ds.syncUnlimited(empty.button);
assert.strictEqual(empty.pressed(), "true");
assert.strictEqual(empty.showsUnlimited(), true);
ds.toggleUnlimited(empty.button);
assert.strictEqual(empty.input.value, "50");
assert.strictEqual(empty.pressed(), "false");
assert.strictEqual(empty.input.readOnly, false);
assert.strictEqual(empty.input.focused, true);

// Without a configured default it still ends on a number rather than staying unlimited.
const bare = control({ value: "" });
ds.syncUnlimited(bare.button);
ds.toggleUnlimited(bare.button);
assert.strictEqual(bare.input.value, "1");
assert.strictEqual(bare.pressed(), "false");

// The number typed before going unlimited comes back.
const typed = control({ value: "20", attrs: { "data-ds-default": "50" } });
ds.syncUnlimited(typed.button);
ds.toggleUnlimited(typed.button);
assert.strictEqual(typed.input.value, "");
assert.strictEqual(typed.pressed(), "true");
ds.toggleUnlimited(typed.button);
assert.strictEqual(typed.input.value, "20");

// A field reading «نامحدود» is never locked, including one the server rendered read-only.
const locked = control({ value: "" });
locked.input.readOnly = true;
ds.syncUnlimited(locked.button);
assert.strictEqual(locked.pressed(), "true");
assert.strictEqual(locked.input.readOnly, false);

// Tapping a field that reads «نامحدود» opens it, and a typed number applies and switches the toggle off.
const tapped = control({ value: "", attrs: { "data-ds-default": "30" } });
ds.syncUnlimited(tapped.button);
ds.unlockUnlimited(tapped.input);
assert.strictEqual(tapped.input.readOnly, false);
assert.strictEqual(tapped.showsUnlimited(), false);
tapped.input.value = "45";
ds.editUnlimited(tapped.input);
assert.strictEqual(tapped.pressed(), "false");
ds.settleUnlimited(tapped.input);
assert.strictEqual(tapped.input.value, "45");
assert.strictEqual(tapped.pressed(), "false");
assert.strictEqual(tapped.input.readOnly, false);

// Leaving the opened field without a number shows «نامحدود» again, as an empty field saves.
const left = control({ value: "" });
ds.syncUnlimited(left.button);
ds.unlockUnlimited(left.input);
ds.settleUnlimited(left.input);
assert.strictEqual(left.pressed(), "true");
assert.strictEqual(left.showsUnlimited(), true);

// Where 0 means no limit, the 0 clears so a number can be typed, and comes back if none is.
const zero = control({ value: "0", zeroIsUnlimited: true });
ds.syncUnlimited(zero.button);
assert.strictEqual(zero.pressed(), "true");
ds.unlockUnlimited(zero.input);
assert.strictEqual(zero.input.value, "");
assert.strictEqual(zero.input.readOnly, false);
ds.settleUnlimited(zero.input);
assert.strictEqual(zero.input.value, "0");
assert.strictEqual(zero.pressed(), "true");
ds.unlockUnlimited(zero.input);
zero.input.value = "12";
ds.editUnlimited(zero.input);
assert.strictEqual(zero.pressed(), "false");
ds.settleUnlimited(zero.input);
assert.strictEqual(zero.input.value, "12");
assert.strictEqual(zero.input.readOnly, false);

// A field with a number is left alone when tapped.
const capped = control({ value: "7" });
ds.syncUnlimited(capped.button);
ds.unlockUnlimited(capped.input);
assert.strictEqual(capped.input.value, "7");
assert.strictEqual(capped.pressed(), "false");
// A field that only means something with a limit (an expiry's time of day) hides while «نامحدود» is on.
const timeField = { hidden: false, closest: () => null };
globalThis.document = { querySelector: (sel) => (sel === "#time-field" ? timeField : null) };
const dated = control({ value: "", attrs: { "data-ds-default": "2030-01-31", "data-ds-unlimited-hide": "#time-field" } });
ds.syncUnlimited(dated.button);
assert.strictEqual(timeField.hidden, true);
ds.toggleUnlimited(dated.button);
assert.strictEqual(dated.input.value, "2030-01-31");
assert.strictEqual(timeField.hidden, false);
ds.toggleUnlimited(dated.button);
assert.strictEqual(timeField.hidden, true);
ds.unlockUnlimited(dated.input);
dated.input.value = "2030-02-10";
ds.editUnlimited(dated.input);
assert.strictEqual(timeField.hidden, false);
delete globalThis.document;
console.log("ds_unlimited_toggle.test.cjs ok");
