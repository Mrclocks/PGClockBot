/* Modals loaded on open: a saved footer never outlives its form, and one open form is sent once. */
const assert = require("node:assert");
const form = require("../app/web/static/fragment-form.js");

function footer(formId) {
  return { removed: false, getAttribute: () => formId, remove() { this.removed = true; } };
}

function modalWith(footers) {
  return { hasAttribute: (name) => name === "data-fragment-modal", querySelectorAll: () => footers };
}

const stale = footer("old-form");
const live = footer("new-form");
form.dropOrphanFooters(modalWith([stale, live]), { getElementById: (id) => (id === "new-form" ? {} : null) });
assert.deepStrictEqual([stale.removed, live.removed], [true, false], "only the footer without a form goes away");

function submit(target, prevented) {
  const event = { target, defaultPrevented: Boolean(prevented), preventDefault() { this.defaultPrevented = true; } };
  form.onSubmit(event);
  return event.defaultPrevented;
}

const inModal = { dataset: {}, closest: () => modalWith([]) };
assert.strictEqual(submit(inModal), false, "the first tap sends the form");
assert.strictEqual(submit(inModal), true, "a second tap while waiting sends nothing");

const stopped = { dataset: {}, closest: () => modalWith([]) };
submit(stopped, true);
assert.strictEqual(submit(stopped), false, "a form stopped by its own checks can be sent later");

const elsewhere = { dataset: {}, closest: () => null };
submit(elsewhere);
assert.strictEqual(submit(elsewhere), false, "forms outside these modals are left alone");
