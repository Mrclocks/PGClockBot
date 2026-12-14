// Logic of the restart wait on «نگهداری سرور»: finished only when the panel answers from a new boot.
const assert = require('node:assert/strict');
const { restartFinished, stageOf, percentFor, nextUrl, STAGES } = require('../app/web/static/restart-wait.js');

assert.equal(restartFinished(null, 'old'), false, 'no answer yet');
assert.equal(restartFinished({ boot_id: 'old' }, 'old'), false, 'the old process still answers');
assert.equal(restartFinished({}, 'old'), false, 'an answer without a boot id');
assert.equal(restartFinished({ boot_id: 'new' }, ''), false, 'nothing to compare with');
assert.equal(restartFinished({ boot_id: 'new' }, 'old'), true, 'a new process answers');

const done = new URL(nextUrl('https://panel.test/tools/maintenance?restarting=old', true));
assert.equal(done.searchParams.get('restarting'), null);
assert.equal(done.searchParams.get('ok'), 'پنل دوباره روشن شد');
const late = new URL(nextUrl('https://panel.test/tools/maintenance?restarting=old', false));
assert.ok(late.searchParams.get('err'));
assert.equal(late.searchParams.get('restarting'), null);
// Stages follow what /health/detail answers.
assert.equal(stageOf({ boot_id: 'old' }, 'old'), 'stopping', 'the old process still answers');
assert.equal(stageOf(null, 'old'), 'starting', 'nothing answers between the two processes');
assert.equal(stageOf({ boot_id: 'new' }, 'old'), 'back', 'a new process answers');

// The bar fills each stage's range with time, never past it, and never moves back.
assert.equal(percentFor('stopping', 0, 0), STAGES.stopping.from);
assert.equal(percentFor('stopping', 10 * 60000, 0), STAGES.stopping.to, 'a long stop waits at the end of its range');
assert.ok(percentFor('starting', 5000, 0) > STAGES.starting.from && percentFor('starting', 5000, 0) < STAGES.starting.to);
assert.equal(percentFor('starting', 0, 60), 60, 'a new stage never moves the bar back');
assert.equal(percentFor('back', 0, 40), 100);
assert.ok(percentFor('starting', 10 * 60000, 0) < 100, 'only a new process fills the bar');
console.log('restart_wait: ok');
