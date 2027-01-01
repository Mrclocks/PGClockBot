/* The writing bar: where a ready text goes in the field, and what is said after a request. */
"use strict";
const assert = require("node:assert/strict");
const test = require("node:test");
const { insert, outcome } = require("../app/web/static/message-editor.js");

test("a ready text fills an empty field and joins a written one at the cursor", () => {
  assert.deepEqual(insert("  ", 1, 1, "<b>سلام</b>"), { value: "<b>سلام</b>", caret: 11 });
  assert.deepEqual(insert("یک سه", 3, 3, "دو "), { value: "یک دو سه", caret: 6 });
  assert.deepEqual(insert("یک xx سه", 3, 5, "دو"), { value: "یک دو سه", caret: 5 });
});

test("an answer without words still says something safe", () => {
  assert.deepEqual(outcome(true, { message: "فرستاده شد" }), { ok: true, text: "فرستاده شد" });
  assert.deepEqual(outcome(false, { error: "برچسب بسته نشده" }), { ok: false, text: "برچسب بسته نشده" });
  for (const data of [null, {}, { detail: "secret" }]) {
    const said = outcome(false, data);
    assert.equal(said.ok, false);
    assert.match(said.text, /اتصال/);
  }
});
