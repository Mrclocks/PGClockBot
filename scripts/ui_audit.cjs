#!/usr/bin/env node
'use strict';
/* Panel UI audit (DESIGN_SYSTEM.md §11): opens every page, its tabs and settings sections, and every window a control
   opens (the ones inside «⋯» menus and the ones filled from the server too, such as a user's card), at each width, and
   reports what the design rules forbid. scripts/ui_audit_page.cjs holds the measurements:
     SCROLL horizontal scroll · LABEL a button label spilling or on two lines · CENTRE label off the middle
     HEIGHT / ROW control heights · GAP / PAD / OUTSIDE cards · RADIUS · FONT · PAIR fields side by side · NAME a field's name too close to its box
     FOLD a closed section of another height · ALONE a lone button short of its line on a phone
     OPENED the box under a choice · MIDDLE a name off the middle of its row · NOTE a settings row that says nothing
     MENU a single action behind «⋯» · DOUBLE two lines at one edge · OFF a coloured button that is off · INK a button without a colour of its own
     CONTRAST text under 4.5, in light and dark · WINDOW a control that opened nothing
     JUMP a page that moved while it was loading
   Usage: node scripts/ui_audit.cjs --base http://127.0.0.1:9000 --user admin --pass '...'
            [--shops shop_a,shop_b] [--widths 320,390,820,1280] [--themes light,dark] [--jobs 4] [--pages /users,/plans] [--motion reduce|no-preference]
            [--json out.json]
   scripts/ui_audit.sh starts a throwaway panel with sample data and runs this against it.
   --shops also signs in as these representatives (same password) and measures their own pages.
   It only opens things: no form is submitted. Exits 1 on a finding, 2 when it could not look. */
const fs = require('node:fs');
const { chromium } = require('playwright');
const { measureLayout, measureContrast, watchJumps, measureJumps } = require('./ui_audit_page.cjs');

const args = Object.fromEntries(process.argv.slice(2).reduce((acc, a, i, all) => {
  if (a.startsWith('--')) acc.push([a.slice(2), all[i + 1] && !all[i + 1].startsWith('--') ? all[i + 1] : '1']);
  return acc; }, []));
const BASE = (args.base || 'http://127.0.0.1:9000').replace(/\/$/, '');
const WIDTHS = (args.widths || '320,390,820,1280').split(',').map(Number);
const THEMES = (args.themes || 'light,dark').split(',');
const JOBS = Number(args.jobs || 4);
const START = ['/home', '/dashboard', '/users', '/resellers', '/tickets', '/finance', '/orders', '/payments', '/plans',
  '/marketing', '/settings', '/pg', '/connection-status', '/security', '/update', '/help', '/finance/payg/3', '/resellers/3/edit',
  '/resellers/4/edit', '/resellers/4/package', '/resellers/plans/90/edit', '/users/11/services/1/plan'];
/** The pages a representative sees of their own subscription; the owner never opens them. */
const SHOP_PAGES = ['/home', '/my-subscription', '/my-subscription/wallet', '/my-subscription/credit', '/my-subscription/charges',
  '/my-subscription/usage'];
/** Only for a representative that may have sub-representatives; the owner's «/resellers» is another page. */
const FAMILY_PAGES = ['/resellers', '/resellers/child-plans', '/resellers/child-requests', '/resellers/child-sales'];
const SKIP = /logout|export|csv|download|delete|remove|purge|reset|restart|\/run|setup|\/media\//i;
const MAX_PAGES = 400;

/** A row's own page or window looks the same for every row: only the first of each kind is opened. */
const kind = (url) => url.replace(/\d+/g, 'N');

/** Signs in with the form's own request, without following it: the panel may answer with its public address. */
async function signIn(browser, username) {
  const context = await browser.newContext();
  const form = await (await context.request.get(BASE + '/login')).text();
  const token = (form.match(/name="csrf_token"[^>]*value="([^"]*)"/) || [])[1] || '';
  const reply = await context.request.post(BASE + '/login', { maxRedirects: 0, headers: { origin: BASE },
    form: { csrf_token: token, username, password: args.pass || '' } });
  if (reply.status() !== 303 || /\/login/.test(reply.headers().location || '')) throw new Error(`sign-in of ${username} answered ${reply.status()}`);
  const state = await context.storageState();
  await context.close();
  return state;
}

/** Every page the start list links to, one of each kind, with its tabs and settings sections. */
async function findPages(browser, state) {
  if (args.pages) return args.pages.split(',');
  const context = await browser.newContext({ storageState: state });
  const queue = [...START], seen = new Set(), pages = [];
  while (queue.length && pages.length < MAX_PAGES) {
    const url = queue.shift();
    // Two pages of one kind in the start list are both wanted: a usage plan and a fixed one show different sections.
    if (seen.has(START.includes(url) ? url : kind(url))) continue;
    seen.add(url); seen.add(kind(url));
    const reply = await context.request.get(BASE + url).catch(() => null);
    if (!reply || !reply.ok() || !/text\/html/.test(reply.headers()['content-type'] || '') || /\/login/.test(reply.url())) continue;
    pages.push(url);
    for (const [, raw] of (await reply.text()).matchAll(/<a\b[^>]*\bhref="(\/[^"#]*)"/g)) {
      const href = raw.replace(/&amp;/g, '&');
      const sameView = /[?&](page|sort|q|cursor|return|next|limit|per_page|flt|filter|status|days|period|from|to)=/.test(href);
      if (!SKIP.test(href) && !sameView && !seen.has(kind(href))) queue.push(href);
    }
  }
  await context.close();
  return pages;
}

/** What a representative's own pages are, with those of its sub-representatives where it has them. */
async function shopPages(browser, state) {
  const context = await browser.newContext({ storageState: state });
  const reply = await context.request.get(BASE + FAMILY_PAGES[0], { maxRedirects: 0 });
  await context.close();
  return reply.ok() ? [...SHOP_PAGES, ...FAMILY_PAGES] : SHOP_PAGES;
}

async function measure(page, where, width, report) {
  const add = (theme, list) => { for (const { rule, text } of list) report.push({ width, theme, where, rule, text }); };
  // What is inside a closed section is measured too.
  await page.evaluate(() => document.querySelectorAll('details.ds-fold').forEach((fold) => { fold.open = true; }));
  add('', await page.evaluate(measureLayout));
  for (const theme of THEMES) {
    await page.evaluate((name) => { document.documentElement.dataset.theme = name; }, theme);
    add(theme, await page.evaluate(measureContrast));
  }
  await page.evaluate((name) => { document.documentElement.dataset.theme = name; }, THEMES[0]);
}

/** Opens each window of the page by its own control and measures it. */
async function openWindows(page, url, width, shared, report) {
  const openers = await page.evaluate(() => [...document.querySelectorAll('[data-modal-open]')].map((el, index) => {
    el.dataset.auditOpener = index;
    return { index, id: el.dataset.modalOpen, from: el.dataset.modalLoad || el.getAttribute('href') || '' };
  }));
  for (const { index, id, from } of openers) {
    const key = `${width} ${kind(url.split('?')[0])} #${id} ${kind(from)}`;
    if (shared.windows.has(key)) continue;
    shared.windows.add(key);
    // A real click event on the control itself, so one inside a closed «⋯» menu opens its window too.
    await page.evaluate((i) => document.querySelector(`[data-audit-opener="${i}"]`)?.click(), index);
    const opened = await page.waitForFunction((name) => {
      const box = document.getElementById(name);
      return box && box.classList.contains('open') && !box.querySelector('[aria-busy="true"], .skeleton, .is-loading');
    }, id, { timeout: 4000 }).catch(() => null);
    if (!opened) report.push({ width, theme: '', where: url, rule: 'WINDOW', text: `#${id} did not open` });
    else {
      shared.opened += 1;
      await page.waitForTimeout(60);
      await measure(page, `${url} #${id}`, width, report);
    }
    await page.keyboard.press('Escape');
    const stuck = await page.waitForFunction(() => !document.querySelector('.ui-modal.open'), null, { timeout: 700 }).then(() => false, () => true);
    if (stuck || page.url() !== shared.address(url)) {
      await page.goto(BASE + url);
      await page.evaluate(() => [...document.querySelectorAll('[data-modal-open]')].forEach((el, i) => { el.dataset.auditOpener = i; }));
    }
  }
}

async function visit(page, url, width, shared, report) {
  const reply = await page.goto(BASE + url).catch(() => null);
  if (!reply || reply.status() >= 400) { report.push({ width, theme: '', where: url, rule: 'WINDOW', text: `page answered ${reply ? reply.status() : 'nothing'}` }); return; }
  await page.evaluate(() => document.fonts.ready);
  // The home page draws its body a second time when its figures arrive (_panel_widgets_defer.html).
  await page.waitForFunction(() => !document.documentElement.hasAttribute('data-panel-widgets-pending')
    && !document.querySelector('#main [aria-busy="true"], #main .skeleton'), null, { timeout: 3000 }).catch(() => null);
  for (const { rule, text } of await page.evaluate(measureJumps)) report.push({ width, theme: '', where: url, rule, text });
  await measure(page, url, width, report);
  await openWindows(page, url, width, shared, report);
}

async function main() {
  const started = Date.now(), browser = await chromium.launch(), report = [];
  const state = await signIn(browser, args.user || 'admin'), pages = await findPages(browser, state);
  const shops = args.shops && !args.pages ? await Promise.all(args.shops.split(',').map(async (name) => {
    const who = await signIn(browser, name);
    return { who, urls: await shopPages(browser, who) };
  })) : [];
  const signedOut = args.pages ? [] : [{ who: undefined, urls: ['/login'] }];
  const work = WIDTHS.flatMap((width) => [...signedOut, { who: state, urls: pages }, ...shops]
    .flatMap(({ who, urls }) => urls.map((url) => ({ width, url, who }))));
  const shared = { windows: new Set(), opened: 0, address: (url) => BASE + url };
  await Promise.all(Array.from({ length: JOBS }, async () => {
    let page = null, at = 0, as = null;
    for (let job = work.shift(); job; job = work.shift()) {
      if (at !== job.width || as !== job.who) {
        if (page) await page.context().close();
        const phone = job.width < 900;
        const context = await browser.newContext({ storageState: job.who, viewport: { width: job.width, height: phone ? 844 : 1000 },
          isMobile: phone, hasTouch: phone, reducedMotion: args.motion || 'reduce', colorScheme: 'light', locale: 'fa-IR', timezoneId: 'Asia/Tehran' });
        await context.addInitScript(watchJumps);
        page = await context.newPage(); at = job.width; as = job.who;
        page.on('dialog', (dialog) => dialog.dismiss());
      }
      await visit(page, job.url, job.width, shared, report).catch((error) => report.push({ width: job.width, theme: '', where: job.url, rule: 'WINDOW', text: `could not measure: ${error.message.split('\n')[0]}` }));
    }
    if (page) await page.context().close();
  }));
  await browser.close();
  const lines = new Map(); // one line per rule and element kind, with the first place it was seen
  for (const { width, theme, where, rule, text } of report) {
    const key = `${rule} | ${text.replace(/«[^»]*»?/g, '').replace(/-?\d+(\.\d+)?px/, '')}`;
    if (!lines.has(key)) lines.set(key, { at: new Set(), text, where, count: 0 });
    const line = lines.get(key);
    line.count += 1; line.at.add(`${width}${theme && ' ' + theme}`);
  }
  for (const [key, { at, text, where, count }] of [...lines].sort()) console.log(`${key.split(' | ')[0]} | ${text} | ${where} | ${[...at].join(', ')} | ${count}x`);
  if (args.json) fs.writeFileSync(args.json, JSON.stringify(report, null, 1));
  console.log(`ui-audit: ${pages.length} pages and ${shared.opened} opened windows at ${WIDTHS.join(', ')}px, ${lines.size} findings, ${Math.round((Date.now() - started) / 1000)}s`);
  // A panel whose windows no longer open, or a list that found no page, must not pass as clean.
  const looked = pages.length && (args.pages || shared.opened);
  if (!looked) console.error('ui-audit could not run: no page or window was opened');
  process.exitCode = !looked ? 2 : lines.size ? 1 : 0;
}

main().catch((error) => { console.error(`ui-audit could not run: ${error.message.split('\n')[0]}`); process.exitCode = 2; });
