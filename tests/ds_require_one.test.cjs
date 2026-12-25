// A form whose group of tags needs one chosen is held back while none is (panel-ds.js, data-ds-require-one).
const assert = require("assert");
const ds = require("../app/web/static/panel-ds.js");

function formWith({ chosen = false, hidden = false } = {}) {
  const form = { hidden: false, parentNode: null };
  const box = { hidden, parentElement: form, querySelector: () => (chosen ? {} : null) };
  form.querySelectorAll = (selector) => (selector === "[data-ds-require-one]" ? [box] : []);
  return { form, box };
}

const empty = formWith();
assert.strictEqual(ds.emptyChoice(empty.form), empty.box);
assert.strictEqual(ds.emptyChoice(formWith({ chosen: true }).form), null);
// With a ready-made template the groups are hidden, and nothing is asked for.
assert.strictEqual(ds.emptyChoice(formWith({ hidden: true }).form), null);
console.log("ds_require_one.test.cjs ok");
