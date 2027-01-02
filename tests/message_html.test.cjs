/* How a staff message is drawn in the panel's previews, and the edits of the writing bar. */
"use strict";
const assert = require("node:assert/strict");
const test = require("node:test");
const { fill, parse, plainText, direction, draw, toggle } = require("../app/web/static/message-html.js");

function fakeDocument() {
  const doc = {
    made: [],
    createTextNode: (text) => ({ text, get textContent() { return text; } }),
    createElement(tag) {
      const el = {
        tag, ownerDocument: doc, children: [], className: "", title: "",
        append(...nodes) { this.children.push(...nodes); },
        replaceChildren(...nodes) { this.children = nodes; },
        get textContent() { return this.children.map((child) => child.textContent).join(""); },
      };
      doc.made.push(tag);
      return el;
    },
  };
  return doc;
}

test("Telegram's tags become elements and their words stay text", () => {
  const doc = fakeDocument();
  const box = doc.createElement("p");
  assert.equal(draw(box, '<b>سلام <i>{name}</i></b> <a href="https://e.example">سایت</a>', { name: "<img src=x>" }), true);
  const [bold, , link] = box.children;
  assert.equal(bold.tag, "b");
  assert.equal(bold.children[1].children[0].text, "<img src=x>");
  assert.deepEqual([link.tag, link.className, link.title], ["span", "tg-link", "https://e.example"]);
});

test("a tag Telegram does not know is shown as typed and never made", () => {
  const doc = fakeDocument();
  const box = doc.createElement("p");
  const hostile = '<script>alert(1)</script><img src=x onerror=alert(1)><constructor>1 < 2';
  draw(box, hostile, {});
  assert.deepEqual(doc.made, ["p"]);
  assert.equal(box.textContent, hostile);
});

test("unclosed, crossed and stray closing tags lose no words", () => {
  for (const text of ["<b>یک <i>دو</b> سه", "</b>یک", "<b>یک"]) {
    assert.equal(plainText(text, {}), text.replace(/<[^>]*>/g, ""));
  }
});

test("entities are decoded once and unknown variables stay", () => {
  assert.equal(plainText("&amp;lt; {user_name} {nope} {constructor}", { user_name: "علی" }), "&lt; علی {nope} {constructor}");
  assert.equal(parse("", {}).length, 0);
  assert.equal(plainText("<b>سلام</b> &lt;دوست&gt;<br>خط دوم", {}), "سلام <دوست>\nخط دوم");
  assert.equal(plainText("یک<blockquote>دو</blockquote>سه"), "یک\nدو\nسه");
  assert.equal(plainText(null), "");
});

test("a second press takes the tag off again", () => {
  const first = toggle("سلام دنیا", 0, 4, "bold");
  assert.deepEqual(first, { value: "<b>سلام</b> دنیا", start: 3, end: 7 });
  assert.deepEqual(toggle(first.value, first.start, first.end, "bold"), { value: "سلام دنیا", start: 0, end: 4 });
});

test("a new link waits with its address selected", () => {
  const made = toggle("سایت ما", 0, 4, "link");
  assert.equal(made.value, '<a href="https://">سایت</a> ما');
  assert.equal(made.value.slice(made.start, made.end), "https://");
  assert.equal(toggle("", 0, 0, "link").value, '<a href="https://">متن لینک</a>');
});

test("only the variables that are known are filled", () => {
  assert.equal(fill("سلام {name}، به {shop_title} {other}", { name: "علی", shop_title: "کلاک" }), "سلام علی، به کلاک {other}");
  assert.equal(fill("{toString}", {}), "{toString}");
  assert.equal(fill(null, {}), "");
});

test("a Persian text is written right to left whatever it starts with", () => {
  for (const text of ["", "  ", "<b>سلام</b>", "{user_name} سلام", "QR سلام", "https://example.com/a سلام", "<b></b>", "{user_name}", '<a href="https://x.y">{url}</a>', "😀 ۱۲", "a < ب"]) {
    assert.equal(direction(text), "rtl", text);
  }
  for (const text of ["hello", "<b>Hello</b> {user_name}"]) assert.equal(direction(text), "ltr", text);
});
