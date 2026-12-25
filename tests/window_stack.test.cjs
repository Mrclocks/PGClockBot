/* Back is one step, a spare history entry is passed over, and saving brings back the right windows. */
const assert = require("node:assert");
const { moveOf } = require("../app/web/static/window-stack.js");
const place = require("../app/web/static/window-place.js");

assert.strictEqual(moveOf(2, 1, 2), "step", "two windows, one back: the top one closes");
assert.strictEqual(moveOf(1, 0, 1), "step", "the last window closes, the page stays");
assert.strictEqual(moveOf(2, 1, 1), "again", "an entry of a window already closed is passed over");
assert.strictEqual(moveOf(1, 0, 0), "again", "with no window open, back leaves the page");
assert.strictEqual(moveOf(0, 1, 0), "none", "forward opens nothing");

const windows = [{ id: "card" }, { id: "message" }];
assert.deepStrictEqual(place.windowsAfter({ windows }, "ok"), [windows[0]], "a sent form goes one step back");
assert.deepStrictEqual(place.windowsAfter({ windows }, "err"), windows, "a refused form is open again");
assert.deepStrictEqual(place.windowsAfter({ windows, isCard: true }, "ok"), windows, "a window of many sections stays");
assert.deepStrictEqual(place.windowsAfter({ windows, isGone: true }, "ok"), [], "a deleted person has no window");

assert.strictEqual(place.pageOf("https://p.test/users?sort=e&edit=5&ok=x&_=1"), place.pageOf("https://p.test/users?sort=e"));
assert.notStrictEqual(place.pageOf("https://p.test/users?sort=e"), place.pageOf("https://p.test/users"));
assert.strictEqual(place.answerOf("https://p.test/users"), null);
// Settings pages answer with «saved» instead of «ok»: the same news, and not a filter of the page.
assert.strictEqual(place.answerOf("https://p.test/settings?tab=limits&saved=1"), "ok");
assert.strictEqual(place.pageOf("https://p.test/settings?tab=limits&saved=1&msg=x"), place.pageOf("https://p.test/settings?tab=limits"));
for (const name of ["password", "bot_token", "api_key", "csrf_token", "card_number"]) {
  assert.ok(place.SECRET.test(name), `${name} is never written down`);
}
