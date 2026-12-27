// Logic of the «تعمیر نصب» progress dialog: the bar only moves forward, a silent panel after the update step
// means a restart, and an answer from a new boot means the repair finished.
const assert = require('node:assert/strict');
const { afterDone, nextView, faPercent, boundedPercent } = require('../app/web/static/repair-progress.js');

const start = { state: 'running', percent: 0, label: 'شروع' };

let view = nextView({ state: 'running', percent: 15, label: 'بکاپ', boot_id: 'a' }, { bootId: 'a', handedOver: false, last: start });
assert.deepEqual(view, { state: 'running', percent: 15, label: 'بکاپ' });

view = nextView({ state: 'idle', percent: 0, label: '', boot_id: 'a' }, { bootId: 'a', handedOver: false, last: view });
assert.equal(view.percent, 15, 'an idle answer before the repair is seen keeps the last view');

view = nextView({ state: 'running', percent: 10, label: 'کمتر', boot_id: 'a' }, { bootId: 'a', handedOver: false, last: view });
assert.equal(view.percent, 15, 'the bar never moves back');

assert.equal(nextView(null, { bootId: 'a', handedOver: false, last: view }), view, 'no answer before the update step');
const restarting = nextView(null, { bootId: 'a', handedOver: true, last: { state: 'running', percent: 80, label: 'x' } });
assert.equal(restarting.state, 'running');
assert.equal(restarting.percent, 97, 'a silent panel after the update step is restarting');

const done = nextView({ state: 'idle', percent: 0, boot_id: 'b' }, { bootId: 'a', handedOver: true, last: restarting });
assert.deepEqual([done.state, done.percent], ['done', 100], 'a new boot means the repair finished');

const failed = nextView({ state: 'error', percent: 5, label: 'نسخهٔ جدیدتری آماده است', boot_id: 'a' }, { bootId: 'a', handedOver: false, last: start });
assert.deepEqual([failed.state, failed.label], ['error', 'نسخهٔ جدیدتری آماده است']);

assert.equal(new URLSearchParams(afterDone('?tab=update&err=x')).get('tab'), 'update', 'the page keeps its tab');
assert.deepEqual([...new URLSearchParams(afterDone('?restarting=1')).keys()], ['ok']);

assert.equal(faPercent(45), '۴۵٪');
for (const bad of [true, NaN, 'x', null, undefined]) assert.equal(boundedPercent(bad), 0, String(bad));
assert.equal(boundedPercent(250), 100);
assert.equal(boundedPercent(-3), 0);
console.log('repair_progress: ok');
