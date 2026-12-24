'use strict';
const assert = require('node:assert');
const test = require('node:test');
const { previewOf, DEFAULT_TEXT } = require('../app/web/static/settings-text-rows.js');

test('an empty text says that the default one is sent', () => {
  assert.equal(previewOf('  \n '), DEFAULT_TEXT);
  assert.equal(previewOf(null), DEFAULT_TEXT);
});

test('the preview is one line without tags', () => {
  assert.equal(previewOf('<b>سلام</b>\n  {full_name}'), 'سلام {full_name}');
});

test('a long text is cut with an ellipsis', () => {
  const line = previewOf('ا'.repeat(300));
  assert.ok(line.length <= 80);
  assert.ok(line.endsWith('…'));
});
