// A modal without a footer (the user and reseller card) ends its last box 24 above the bottom edge plus the safe
// area, so the box does not sit on the bottom of the sheet; a footer or a dialog keeps its own spacing.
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

const STATIC = path.join(__dirname, '../app/web/static');
// panel.css starts with a byte order mark; inlined, it would spoil the :root rule that holds the tokens.
const sheet = (name) => fs.readFileSync(path.join(STATIC, name), 'utf8').replace(/^﻿/, '');

function modal(id, { dialog = false, footer = false } = {}) {
  const foot = footer ? '<div class="ds-foot"><button class="btn">ذخیره</button></div>' : '';
  return `<div class="ui-modal ds${dialog ? ' ds-dialog' : ''}" id="${id}">
    <div class="ui-modal-panel" data-scroll-shell="1"><div class="ui-modal-scroll">
      <div class="edit-modal-body"><section class="edit-section">باکس آخر</section></div>${foot}
    </div></div></div>`;
}

const PAGE = `<!doctype html><html lang="fa" dir="rtl"><body>
  ${modal('card')}${modal('form', { footer: true })}${modal('progress', { dialog: true })}</body></html>`;

async function bottomPadding(page, id) {
  return page.$eval(`#${id} .ui-modal-scroll`, (el) => getComputedStyle(el).paddingBottom);
}

test('a modal without a footer ends 24 above the edge; footers and dialogs keep theirs', { skip: !chromium }, async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.setContent(PAGE);
    await page.addStyleTag({ content: sheet('panel.css') });
    await page.addStyleTag({ content: sheet('panel-ds.css') });
    assert.equal(await bottomPadding(page, 'card'), '24px');
    assert.equal(await bottomPadding(page, 'form'), '16px');
    assert.equal(await bottomPadding(page, 'progress'), '16px');
  } finally {
    await browser.close();
  }
});
