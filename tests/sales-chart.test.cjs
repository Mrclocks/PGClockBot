'use strict';
const assert = require('assert');
const chart = require('../app/web/static/sales-chart.js');

assert.strictEqual(chart.compactToman(4820000), '۴٫۸۲ میلیون');
assert.strictEqual(chart.compactToman(250000), '۲۵۰ هزار');
assert.strictEqual(chart.compactToman(1000000), '۱ میلیون');
assert.strictEqual(chart.compactToman(900), '۹۰۰');
assert.strictEqual(chart.compactToman(0), '۰');
assert.strictEqual(chart.fullToman(27420000), '۲۷٬۴۲۰٬۰۰۰');

assert.strictEqual(chart.compactToman(1500), '۱٫۵ هزار');

// The scale covers the peak with headroom but leaves no more than about half of the plot empty.
for (const peak of [900, 1500, 5800000, 6100000, 8500000, 10000000, 27420000, 999999999]) {
  const scale = chart.niceScale(peak);
  assert.ok(scale.max >= peak * 1.1, `headroom above ${peak}`);
  assert.ok(peak / scale.max >= 0.55, `${peak} fills the plot (max ${scale.max})`);
  assert.strictEqual(scale.max, scale.step * 4);
}
assert.strictEqual(chart.niceScale(6100000).max, 8000000);
assert.ok(chart.niceScale(0).step > 0, 'empty data still has a scale');

// Counts (orders, new users) step by whole numbers and still cover the peak.
for (const peak of [0, 1, 3, 7, 11, 37, 240]) {
  const scale = chart.niceCountScale(peak);
  assert.ok(Number.isInteger(scale.step) && scale.step >= 1, `whole step for ${peak}`);
  assert.ok(scale.max >= peak, `covers ${peak}`);
  assert.strictEqual(scale.max, scale.step * 4);
}
assert.strictEqual(chart.niceCountScale(3).max, 4);

// Oldest day at the right, today at the left, each in the middle of an equal share of the width.
assert.strictEqual(chart.dayX(0, 7, 700), 650);
assert.strictEqual(chart.dayX(6, 7, 700), 50);
assert.strictEqual(chart.dayX(3, 7, 700), 350);
assert.strictEqual(chart.dayX(0, 1, 600), 300);

// Bars never touch and stay inside the plot, whatever the number of days and the width of the screen.
for (const [count, width] of [[1, 260], [7, 260], [30, 260], [30, 900], [7, 1200]]) {
  const size = chart.barWidth(count, width);
  assert.ok(size <= 22 && size < width / count, `${count} days in ${width}`);
  assert.ok(chart.dayX(count - 1, count, width) - size / 2 >= 0, 'today is not cut');
  assert.ok(chart.dayX(0, count, width) + size / 2 <= width, 'the oldest day is not cut');
}

// A bar is as high as its figure; a day without anything is a low mark standing on the base line.
assert.strictEqual(chart.barPath(50, 20, 100, 20), 'M40,100 V30 A10,10 0 0 1 60,30 V100 Z');
assert.strictEqual(chart.barPath(50, 100, 100, 20), 'M40,100 V100 A10,10 0 0 1 60,100 V100 Z');
console.log('sales-chart ok');

// Traffic: the largest unit that keeps the figure at one or more, and round steps in that unit.
assert.strictEqual(chart.formatBytes(0), '۰ بایت');
assert.strictEqual(chart.formatBytes(12.5 * Math.pow(1024, 3)), '۱۲٫۵ گیگابایت');
assert.strictEqual(chart.formatBytes(2 * Math.pow(1024, 4)), '۲ ترابایت');
const traffic = chart.niceByteScale(7 * Math.pow(1024, 3));
assert.strictEqual(traffic.step / Math.pow(1024, 3), 2);
assert.ok(traffic.max >= 7 * Math.pow(1024, 3));
assert.ok(chart.niceByteScale(0).step > 0);

// A day is drawn by its hours: 24 bars never touch on a phone either.
assert.ok(chart.barWidth(24, 260) < 260 / 24);
