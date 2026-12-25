'use strict';
const assert = require('node:assert');
const test = require('node:test');
const { sizeText, progressText, isPicture } = require('../app/web/static/upload-box.js');

test('a size is short and in Persian digits', () => {
  assert.equal(sizeText(240 * 1024), '۲۴۰ کیلوبایت');
  assert.equal(sizeText(3.5 * 1024 * 1024), '۳٫۵ مگابایت');
  assert.equal(sizeText(12), '۱ کیلوبایت');
});

test('the way of a file is told in percent', () => assert.equal(progressText(61.6), 'در حال فرستادن، ۶۲٪'));

test('only pictures a browser draws are shown as pictures', () => {
  assert.equal(isPicture({ type: 'image/jpeg' }), true);
  ['image/svg+xml', 'application/pdf', 'video/mp4', ''].forEach((type) => assert.equal(isPicture({ type }), false, type));
  assert.equal(isPicture(null), false);
});
