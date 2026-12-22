const assert = require('node:assert/strict');
const { viewOf, faNumber } = require('../app/web/static/pg-bulk-progress.js');

assert.equal(faNumber(1234567), '۱٬۲۳۴٬۵۶۷');
assert.equal(faNumber(undefined), '۰');
assert.equal(viewOf(null), null);
assert.equal(viewOf({ error: 'x' }), null, 'an answer without a state never ends the page');
assert.deepEqual(viewOf({ open: false }), { ended: true });
const view = viewOf({ open: true, percent: 140, handled: 1200, total: 3000, label: 'x', waiting: true });
assert.equal(view.percent, 100);
assert.equal(view.handled, '۱٬۲۰۰');
assert.equal(view.tone, 'warn');
