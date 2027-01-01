const assert = require('node:assert/strict');
const { COUNT_MS, bounded, countedTo, stageAt, stageState } = require('../app/web/static/progress-bar.js');

for (const bad of [true, NaN, 'x', null, undefined, -3]) assert.equal(bounded(bad), 0, String(bad));
assert.equal(bounded(250), 100);
assert.equal(bounded('45'), 45);

// The stage a percent belongs to: a boundary starts the next one.
assert.deepEqual([0, 29, 30, 79, 100].map((percent) => stageAt(percent, [0, 30, 80])), [0, 0, 1, 1, 2]);

const states = (at, tone) => [0, 1, 2].map((index) => stageState(index, at, tone));
assert.deepEqual(states(1, ''), ['done', 'now', 'next']);
assert.deepEqual(states(1, 'err'), ['done', 'stop', 'next'], 'a job that stopped is red where it stopped');
assert.deepEqual(states(1, 'ok'), ['done', 'done', 'done']);
assert.deepEqual(states(3, ''), ['done', 'done', 'done']);
assert.deepEqual(states(-1, ''), ['next', 'next', 'next']);

// The figure runs to its new value and never passes it.
assert.equal(countedTo(20, 60, 0), 20);
assert.equal(countedTo(20, 60, COUNT_MS), 60);
for (let step = 0; step <= 20; step += 1) {
  const shown = countedTo(20, 60, (step / 20) * COUNT_MS);
  assert.ok(shown >= 20 && shown <= 60, String(shown));
}
console.log('progress_bar: ok');
