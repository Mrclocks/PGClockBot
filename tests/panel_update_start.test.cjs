// Starting an update from the settings page must send the session's CSRF token; a missing token
// helper used to throw inside the click handler, so the update never started.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

let chromium = null;
try {
  ({ chromium } = require('playwright'));
} catch (_) {
  chromium = null;
}

const PANEL_JS = fs.readFileSync(path.join(__dirname, '../app/web/static/panel.js'), 'utf8');
const TOKEN = 'csrf-token-for-test';
const PAGE = `<!doctype html><html><head><meta name="csrf-token" content="${TOKEN}"></head><body>
  <div id="upd-root" data-can-start="1" data-remote="v9.9.9" data-channel="main">
    <span id="upd-state"></span>
    <button id="upd-start" type="button">شروع به‌روزرسانی</button>
  </div></body></html>`;

test('the start button posts the CSRF token to /update/start', { skip: !chromium }, async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', (err) => errors.push(String(err)));
    await page.route('http://panel.test/', (route) => route.fulfill({ contentType: 'text/html', body: PAGE }));
    let started;
    const request = new Promise((resolve) => { started = resolve; });
    await page.route('http://panel.test/update/start', (route) => {
      started(route.request());
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ok: false, error: 'stop' }) });
    });
    await page.goto('http://panel.test/');
    for (const name of ['fa-number.js', 'progress-bar.js']) await page.addScriptTag({ path: path.join(__dirname, '../app/web/static', name) });
    await page.addScriptTag({ content: PANEL_JS });
    await page.evaluate(() => document.dispatchEvent(new Event('DOMContentLoaded')));
    await page.click('#upd-start');
    const sent = await Promise.race([
      request,
      new Promise((resolve) => setTimeout(() => resolve(null), 3000)),
    ]);
    assert.ok(sent, `no request to /update/start; page errors: ${errors.join(' | ')}`);
    assert.equal(sent.headers()['x-csrf-token'], TOKEN);
    assert.equal(JSON.parse(sent.postData()).csrf_token, TOKEN);
  } finally {
    await browser.close();
  }
});
