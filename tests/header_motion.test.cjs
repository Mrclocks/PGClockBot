const test = require('node:test');
const assert = require('node:assert/strict');

const {
  nextFoldState, isWeakDevice, holdsPageScroll, waitsForTransition, searchPin,
  TOP_ZONE, FOLD_AFTER, OPEN_AFTER, TRANSITION_WAIT_MS,
} = require('../app/web/static/header-motion.js');

function run(positions) {
  let state = { folded: false, anchor: 0 };
  const seen = [];
  for (const y of positions) {
    state = nextFoldState(state, y);
    seen.push(state.folded);
  }
  return { state, seen };
}

test('the brand stays open at the top of the page', () => {
  assert.deepEqual(run([0, 10, TOP_ZONE]).seen, [false, false, false]);
});

test('scrolling down past the top folds the brand', () => {
  const { state } = run([0, 40, 80, 160]);
  assert.equal(state.folded, true);
  assert.equal(state.anchor, 160);
});

test('a jitter smaller than the fold distance does not fold it', () => {
  const start = { folded: false, anchor: 100 };
  assert.equal(nextFoldState(start, 100 + FOLD_AFTER - 1).folded, false);
  assert.equal(nextFoldState(start, 100 + FOLD_AFTER).folded, true);
});

test('scrolling back up a little keeps it folded, a clear scroll up opens it', () => {
  const folded = { folded: true, anchor: 600 };
  assert.equal(nextFoldState(folded, 600 - OPEN_AFTER + 1).folded, true);
  assert.equal(nextFoldState(folded, 600 - OPEN_AFTER).folded, false);
});

test('the distance to open counts from the deepest point reached', () => {
  const { state } = run([0, 200, 500, 480, 700]);
  assert.equal(state.folded, true);
  assert.equal(state.anchor, 700);
  assert.equal(nextFoldState(state, 700 - OPEN_AFTER).folded, false);
});

test('returning to the top always opens it, even from far below', () => {
  assert.equal(nextFoldState({ folded: true, anchor: 4000 }, 0).folded, false);
});

test('a page opened already scrolled (back navigation) starts folded', () => {
  assert.equal(nextFoldState({ folded: false, anchor: 0 }, 900).folded, true);
});

test('odd positions (negative overscroll, missing values) count as the top', () => {
  assert.equal(nextFoldState({ folded: true, anchor: 300 }, -40).folded, false);
  assert.equal(nextFoldState({ folded: true, anchor: 300 }, undefined).folded, false);
  assert.equal(nextFoldState({ folded: true, anchor: 300 }, Number.NaN).folded, false);
});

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
