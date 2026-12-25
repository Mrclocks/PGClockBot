'use strict';
const assert = require('node:assert');
const test = require('node:test');
const { pressed } = require('../app/web/static/order-board.js');

const ORDER = ['shop', 'wallet', 'support'];

test('an item moves one place and stops at the ends', () => {
  assert.deepEqual(pressed(ORDER, 'wallet', 'up'), ['wallet', 'shop', 'support']);
  assert.deepEqual(pressed(ORDER, 'wallet', 'down'), ['shop', 'support', 'wallet']);
  assert.equal(pressed(ORDER, 'shop', 'up'), null);
  assert.equal(pressed(ORDER, 'support', 'down'), null);
  assert.deepEqual(ORDER, ['shop', 'wallet', 'support']);
});

test('an item leaves and comes back at the end, but a required one never leaves', () => {
  assert.deepEqual(pressed(ORDER, 'wallet', 'remove'), ['shop', 'support']);
  assert.deepEqual(pressed(['shop'], 'wallet', 'add'), ['shop', 'wallet']);
  assert.equal(pressed(ORDER, 'shop', 'remove', true), null);
  assert.equal(pressed(ORDER, 'shop', 'add'), null);
});
