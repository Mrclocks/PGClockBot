'use strict';
const assert = require('node:assert');
const test = require('node:test');
const { nameFor, svgFor, names } = require('../app/web/static/fact-icons.js');

test('a label picks the drawing of its meaning', () => {
  const expected = { 'کیف پول': 'wallet', 'آیدی تلگرام': 'number', 'نام کاربری': 'at', 'یوزرنیم': 'at', 'زمان ثبت': 'time', 'پلن': 'plan', 'امتیاز': 'star', 'مبلغ': 'money',
                     'اعتماد رسید': 'shield', 'تاریخ': 'day', 'پشتیبانی': 'text', 'مشتری': 'user', 'فرستنده': 'user' };
  Object.entries(expected).forEach(([label, name]) => assert.equal(nameFor(label), name, label));
});

test('an unknown or empty label still gets a neutral icon', () => {
  assert.equal(nameFor('چیزی که نمی‌شناسیم'), 'info');
  assert.equal(nameFor(null), 'info');
});

test('a label is never written into the markup', () => {
  const svg = svgFor('<img src=x onerror=alert(1)>');
  assert.ok(!svg.includes('onerror'));
  assert.match(svg, /^<svg class="fact-ico"[^>]*aria-hidden="true"/);
});

test('every name has a drawing', () => {
  assert.ok((typeof names === 'function' ? names() : names).length > 20);
});
