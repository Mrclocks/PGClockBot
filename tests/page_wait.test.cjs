// Between a tap and the next page (page-wait.js): the grey places of its cards come only when the page is late, and
// never stay after a form that was stopped.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const wait = require('../app/web/static/page-wait.js');

let chromium = null;
try {
  ({ chromium } = require('playwright'));
} catch (_) {
  chromium = null;
}

const HERE = 'https://panel.test/users?q=ali';
const at = (address) => new URL(address, HERE);
const link = (href, extra = {}) => ({
  target: extra.target || '',
  hasAttribute: (name) => name in extra,
  getAttribute: (name) => (name === 'href' ? href : extra[name] ?? null),
});

test('each kind of page has its own general shape', () => {
  const shapes = { '/home': 'home', '/users': 'list', '/finance?tab=orders': 'list', '/finance?tab=reports': 'figures',
    '/pg': 'figures', '/pg/users': 'list', '/pg/structure': 'menu', '/store': 'menu', '/settings?tab=system': 'menu',
    '/settings?tab=payment': 'form', '/finance?tab=orders&settings=payment': 'form', '/users/12': 'form' };
  for (const [address, shape] of Object.entries(shapes)) assert.equal(wait.guessPage(at(address)).shape, shape, address);
  for (const page of Object.values(shapes)) assert.ok(wait.SHAPES[page], page);
  assert.deepEqual(wait.guessPage(at('/finance?settings=list')), { shape: 'form', hasTabs: false, hasSearch: false });
  assert.equal(wait.guessPage(at('/users')).hasTabs, true);
});

test('only a link that opens another page of the panel here starts the wait', () => {
  assert.equal(wait.opensPage(link('/plans'), HERE), true);
  assert.equal(wait.opensPage(link('/users?q=sara'), HERE), true);
  for (const [name, item] of Object.entries({
    'another tab': link('/plans', { target: '_blank' }), 'a download': link('/backup/1', { download: '' }),
    'a window': link('/plans', { 'data-modal-open': 'm' }), 'marked': link('/export', { 'data-no-wait': '' }),
    'a file': link('/finance/payg.csv'), 'a place on this page': link('#top'), 'the same page with a place': link('/users?q=ali#top'),
    'off': link('/plans', { 'aria-disabled': 'true' }), 'another site': link('https://other.test/'), 'a script': link('javascript:void 0'),
    'nothing': null,
  })) assert.equal(wait.opensPage(item, HERE), false, name);
});

test('a page is remembered once, whatever is searched in it, and the oldest one makes room', () => {
  assert.equal(wait.pageKey(at('/users?q=a&page=2')), wait.pageKey(at('/users')));
  assert.notEqual(wait.pageKey(at('/finance?tab=orders')), wait.pageKey(at('/finance?tab=reports')));
  let pages = null;
  for (let i = 0; i < 90; i += 1) pages = wait.withPage(pages, `/p${i}`, { title: String(i) });
  pages = wait.withPage(pages, '/p89', { title: 'new' });
  assert.equal(pages.length, 80);
  assert.deepEqual(pages.at(-1), ['/p89', { title: 'new' }]);
  assert.equal(pages.filter(([key]) => key === '/p89').length, 1);
});

const read = (name) => fs.readFileSync(path.join(__dirname, '../app/web/static', name), 'utf8');
const PAGE = `<!doctype html><html><head><meta charset="utf-8"><style>[hidden]{display:none}</style></head><body><main class="main"><div class="main-body">
  <header class="page-head" data-page-head="capsule"><div class="page-head-main"><h1>کاربران</h1></div></header>
  <a id="next" href="/plans">پلن‌ها</a><a id="file" href="/plans" data-no-wait>فایل</a>
  <form method="post" action="/reject"><label class="form-field">علت رد<textarea name="note" required></textarea></label>
    <button id="send" type="submit">رد درخواست</button></form>
  <form method="post" action="/reject" data-confirm="مطمئنید؟"><button id="ask" type="submit">حذف</button></form>
  </div><div class="page-wait" id="page-wait" hidden><div class="page-wait-body"></div></div>
  <template id="page-wait-back"><span class="page-back"></span></template></main></body></html>`;

async function withPage(run) {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    // «No content» leaves this page where it is, as a server that has not answered yet does.
    await page.route('**/*', (route) => (route.request().url() === 'http://panel.test/users'
      ? route.fulfill({ contentType: 'text/html', body: PAGE }) : route.fulfill({ status: 204 })));
    await page.goto('http://panel.test/users');
    await page.addScriptTag({ content: read('panel.js') });
    await page.addScriptTag({ content: read('page-wait.js') });
    await page.evaluate(() => document.dispatchEvent(new Event('DOMContentLoaded')));
    await run(page);
  } finally {
    await browser.close();
  }
}
const isHidden = (page) => page.$eval('#page-wait', (cover) => cover.hidden);

test('a late page shows its places, and coming back clears them', { skip: !chromium }, () => withPage(async (page) => {
  await page.click('#next', { noWaitAfter: true });
  assert.equal(await isHidden(page), true, 'a page that comes at once shows nothing in between');
  await page.waitForTimeout(wait.SHOW_AFTER_MS + 100);
  assert.equal(await isHidden(page), false);
  assert.notEqual(await page.$eval('.page-wait-body', (body) => body.children.length), 0);
  assert.equal(await page.$eval('h1', (title) => title.textContent), '', 'no name of another page stays in the header');
  await page.evaluate(() => window.dispatchEvent(new Event('pageshow')));
  assert.equal(await isHidden(page), true);
  assert.equal(await page.$eval('h1', (title) => title.textContent), 'کاربران');
}));

test('the sign-in page forgets the pages the last person opened', { skip: !chromium }, () => withPage(async (page) => {
  const kept = () => page.evaluate(() => sessionStorage.getItem('panel-pages'));
  assert.match(await kept(), /کاربران/);
  await page.evaluate(() => document.querySelector('.main').remove());
  await page.addScriptTag({ content: read('page-wait.js') });
  assert.equal(await kept(), null);
}));

test('a link to a file leaves the page as it is', { skip: !chromium }, () => withPage(async (page) => {
  await page.click('#file', { noWaitAfter: true });
  await page.waitForTimeout(wait.SHOW_AFTER_MS + 100);
  assert.equal(await isHidden(page), true);
}));

test('a form the validator blocks does not start the wait', { skip: !chromium }, () => withPage(async (page) => {
  await page.click('#send', { noWaitAfter: true });
  await page.waitForTimeout(wait.SEND_AFTER_MS + 100);
  assert.equal(await isHidden(page), true);
  assert.equal(await page.$$eval('.field-error', (nodes) => nodes.length), 1);
}));

test('a sent form keeps its page in sight at first', { skip: !chromium }, () => withPage(async (page) => {
  await page.fill('textarea[name="note"]', 'تکراری است');
  await page.click('#send', { noWaitAfter: true });
  await page.waitForTimeout(wait.SHOW_AFTER_MS + 50);
  assert.equal(await isHidden(page), true);
  await page.waitForTimeout(wait.SEND_AFTER_MS);
  assert.equal(await isHidden(page), false);
}));

test('where a leaving page draws nothing more, the grey places come with the tap', () => {
  const iPhone = 'Mozilla/5.0 (iPhone; CPU iPhone OS 26_3 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.3 Mobile/15E148 Safari/604.1';
  const chrome = 'Mozilla/5.0 (Linux; Android 16) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Mobile Safari/537.36';
  assert.equal(wait.isWebKit(iPhone), true);
  assert.equal(wait.isWebKit(iPhone.replace('Version/27.3', 'CriOS/140.0')), true, 'every browser of an iPhone');
  assert.equal(wait.isWebKit(chrome), false);
  assert.equal(wait.waitBefore(true, undefined), 0, 'a page nobody opened yet');
  assert.equal(wait.waitBefore(true, 400), 0);
  assert.equal(wait.waitBefore(true, 60), wait.SHOW_AFTER_MS, 'it was here at once the last time');
  assert.equal(wait.waitBefore(false, 400), wait.SHOW_AFTER_MS);
});

test('the cover of a phone reaches past the screen and stays within the page', () => {
  assert.deepEqual(wait.coverPlace(0, 800, 1000, 5000), { from: -400, height: 1600 });
  assert.deepEqual(wait.coverPlace(0, 800, 0, 900), { from: 0, height: 900 });
  assert.deepEqual(wait.coverPlace(200, 800, 0, 5000), { from: 200, height: 1000 });
});

test('a form that asks first does not start the wait before the answer', { skip: !chromium }, () => withPage(async (page) => {
  await page.evaluate(() => { window.panelConfirm = () => new Promise(() => {}); });
  await page.click('#ask', { noWaitAfter: true });
  await page.waitForTimeout(wait.SEND_AFTER_MS + 100);
  assert.equal(await isHidden(page), true);
}));
