'use strict';
const assert = require('node:assert');
const { toggle } = require('../app/web/static/side-nav.js');

function parts(open) {
  const pages = { hidden: !open };
  const attrs = { 'aria-expanded': String(open), 'aria-controls': 'area-pages-finance' };
  const button = { getAttribute: (n) => attrs[n], setAttribute: (n, v) => { attrs[n] = v; } };
  return { pages, attrs, button, doc: { getElementById: (id) => (id === 'area-pages-finance' ? pages : null) } };
}

const closed = parts(false);
assert.strictEqual(toggle(closed.button, closed.doc), true);
assert.strictEqual(closed.pages.hidden, false);
assert.strictEqual(closed.attrs['aria-expanded'], 'true');
assert.strictEqual(toggle(closed.button, closed.doc), false);
assert.strictEqual(closed.pages.hidden, true);
assert.strictEqual(closed.attrs['aria-expanded'], 'false');

// A button whose list is missing says nothing changed.
const lost = parts(false);
assert.strictEqual(toggle(lost.button, { getElementById: () => null }), false);
assert.strictEqual(lost.attrs['aria-expanded'], 'false');
console.log('side-nav ok');
