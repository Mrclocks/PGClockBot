// A bot button's stored style reaches a data-tone attribute in the panel's settings editors; only a
// known tone may get there, so a style saved or imported as markup cannot add attributes or tags.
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

async function withPanel(run) {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.route('http://panel.test/', (route) => route.fulfill({ contentType: 'text/html', body: '<!doctype html><body></body>' }));
    await page.goto('http://panel.test/');
    await page.addScriptTag({ content: PANEL_JS });
    await run(page);
  } finally {
    await browser.close();
  }
}

test('known tones are kept and everything else shows as the default tone', { skip: !chromium }, async () => {
  await withPanel(async (page) => {
    const tones = await page.evaluate(() => (
      ['default', 'primary', 'success', 'danger', 'inherit', '', null, '" onmouseover="alert(1)', '<img src=x>']
        .map((value) => window.buttonTone(value))
    ));
    assert.deepEqual(tones, ['default', 'primary', 'success', 'danger', 'default', 'default', 'default', 'default', 'default']);
  });
});
