'use strict';
const assert = require('node:assert');
const test = require('node:test');
const { platformOf, shouldShow, QUIET_MS } = require('../app/web/static/install-hint.js');

const AGENTS = {
  ios: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1',
  android: 'Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Mobile Safari/537.36',
  desktop: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36',
  mac: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Safari/605.1.15',
};

test('each device gets its own steps', () => {
  Object.entries(AGENTS).forEach(([name, userAgent]) => assert.equal(platformOf({ userAgent }), name));
});

test('an iPad that calls itself a Mac gets the steps of iOS', () => {
  assert.equal(platformOf({ userAgent: AGENTS.mac, platform: 'MacIntel', maxTouchPoints: 5 }), 'ios');
});

test('a browser that cannot install gets no offer', () => {
  assert.equal(platformOf({ userAgent: 'Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0' }), '');
  assert.equal(shouldShow({ platform: '', isInstalled: false, now: 1 }), false);
});

test('the installed app never offers itself', () => {
  assert.equal(shouldShow({ platform: 'ios', isInstalled: true, now: 1 }), false);
});

test('a closed offer stays away for thirty days', () => {
  const now = 10 * QUIET_MS;
  const at = (closedAt) => shouldShow({ platform: 'ios', isInstalled: false, now, closedAt });
  assert.equal(at(null), true);
  assert.equal(at(now - QUIET_MS + 1), false);
  assert.equal(at(now - QUIET_MS), true);
});
