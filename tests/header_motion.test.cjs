const test = require('node:test');
const assert = require('node:assert/strict');

const {
  isWeakDevice, holdsPageScroll, waitsForTransition, searchPin,
  TRANSITION_WAIT_MS,
} = require('../app/web/static/header-motion.js');

test('a phone below the top memory tier skips the page morph', () => {
  assert.equal(isWeakDevice({ deviceMemory: 2, hardwareConcurrency: 8 }), true);
  assert.equal(isWeakDevice({ deviceMemory: 4, hardwareConcurrency: 8 }), true);
  assert.equal(isWeakDevice({ deviceMemory: 0.5 }), true);
});

test('a top-tier phone keeps the page morph', () => {
  assert.equal(isWeakDevice({ deviceMemory: 8, hardwareConcurrency: 8 }), false);
  assert.equal(isWeakDevice({ deviceMemory: 16, hardwareConcurrency: 4 }), false);
});

test('a browser that reports no memory (Safari) is never judged weak', () => {
  assert.equal(isWeakDevice({ hardwareConcurrency: 2 }), false);
  assert.equal(isWeakDevice({}), false);
  assert.equal(isWeakDevice(undefined), false);
});

test('with the visible area at the top of the page the header does not move', () => {
  const pin = searchPin({ offsetTop: 0, height: 844 }, 76);
  assert.equal(pin.shift, 0);
  assert.equal(pin.resultsMax, 844 - 76 - 8 - 16);
});

test('with the keyboard up and the visible area scrolled, the header follows it down', () => {
  const pin = searchPin({ offsetTop: 312.6, height: 420 }, 76);
  assert.equal(pin.shift, 313);
  assert.equal(pin.resultsMax, 420 - 76 - 8 - 16);
});

test('the results never get shorter than two rows, even on a tiny visible area', () => {
  assert.equal(searchPin({ offsetTop: 0, height: 150 }, 76).resultsMax, 96);
});

test('odd viewport values (missing, negative) count as the top', () => {
  assert.deepEqual(searchPin({ offsetTop: -20, height: 600 }, 76), { shift: 0, resultsMax: 500 });
  assert.equal(searchPin(undefined, 76).shift, 0);
});

test('while the search has the keyboard the page holds still', () => {
  assert.equal(holdsPageScroll({ searching: true, inResults: false, resultsScroll: false }), true);
});

test('the results list scrolls itself when it has more than it shows', () => {
  assert.equal(holdsPageScroll({ searching: true, inResults: true, resultsScroll: true }), false);
  assert.equal(holdsPageScroll({ searching: true, inResults: true, resultsScroll: false }), true);
});

test('without the search the page scrolls as usual', () => {
  assert.equal(holdsPageScroll({ searching: false, inResults: false, resultsScroll: false }), false);
  assert.equal(holdsPageScroll(undefined), false);
});

test('the bar is set afresh once the page transition ends', () => {
  assert.equal(waitsForTransition(true, 100), true);
  assert.equal(waitsForTransition(false, 100), false);
});

test('a transition that never reports its end does not keep the bar waiting', () => {
  assert.equal(waitsForTransition(true, TRANSITION_WAIT_MS), false);
  assert.equal(waitsForTransition(undefined, 0), false);
});
