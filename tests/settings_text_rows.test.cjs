'use strict';
const assert = require('node:assert');
const test = require('node:test');
const { previewOf, directionOf, DEFAULT_TEXT } = require('../app/web/static/settings-text-rows.js');

test('an empty text says that the default one is sent', () => {
  assert.equal(previewOf('  \n '), DEFAULT_TEXT);
  assert.equal(previewOf(null), DEFAULT_TEXT);
  assert.equal(previewOf('', undefined), DEFAULT_TEXT);
});

test('an empty text without a default says what the page gives it', () => {
  assert.equal(previewOf('', 'نوشته نشده'), 'نوشته نشده');
  assert.equal(previewOf('متن', 'نوشته نشده'), 'متن');
});

test('the preview is one line without tags', () => {
  assert.equal(previewOf('<b>سلام</b>\n  {full_name}'), 'سلام {full_name}');
});

test('a long text is cut with an ellipsis', () => {
  const line = previewOf('ا'.repeat(300));
  assert.ok(line.length <= 80);
  assert.ok(line.endsWith('…'));
});

test('a Persian line that starts with an emoji or a Latin word reads from the right', () => {
  assert.equal(directionOf('📱 QR اشتراک را اسکن کنید'), 'rtl');
  assert.equal(directionOf('Welcome {name}'), 'auto');
});
