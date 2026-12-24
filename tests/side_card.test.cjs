'use strict';
const assert = require('node:assert');
const test = require('node:test');
const { keyOf, addressWith } = require('../app/web/static/side-card.js');

test('a person is named by id, another row by its own key', () => {
  assert.equal(keyOf('users:3', '/users/12/card?from=users'), 'u12');
  assert.equal(keyOf(':213', null), ':213');
  assert.equal(keyOf('codes:/charge-codes/1/toggle', ''), 'codes:/charge-codes/1/toggle');
});

test('a row that only its place tells apart is not written in the address', () => {
  assert.equal(keyOf('codes:#4', null), '');
  assert.equal(keyOf(null, null), '');
});

test('the address keeps its filters and anchor around the open item', () => {
  const page = 'https://panel.test/finance?tab=orders&page=2#list';
  const open = addressWith(page, ':213');
  assert.equal(open, '/finance?tab=orders&page=2&card=%3A213#list');
  assert.equal(addressWith('https://panel.test' + open, ''), '/finance?tab=orders&page=2#list');
});
