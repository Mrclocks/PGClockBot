// «منتظر شما» on the home page: «بعدی» walks the cards and returns to the first; the dots follow the finger.
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const listeners = {};
class Element {}
// Right to left: the second card starts to the left of the first, and scrollLeft is negative.
const cards = [0, -300, -600].map((offsetLeft) => ({ offsetLeft }));
const dots = cards.map(() => ({ on: false, classList: { toggle(_name, value) { this.owner.on = value; } } }));
dots.forEach((dot) => { dot.classList.owner = dot; });
const track = {
  scrollLeft: 0,
  querySelectorAll: () => cards,
  scrollTo({ left, behavior }) { this.scrollLeft = left; this.behavior = behavior; },
};
const deck = { querySelector: () => track, querySelectorAll: () => dots };
let calm = false;
vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../app/web/static/home-deck.js"), "utf8"), {
  Element,
  Math,
  Array,
  requestAnimationFrame: (run) => { run(); return 0; },
  window: { matchMedia: () => ({ get matches() { return calm; } }) },
  document: { addEventListener: (name, fn) => { listeners[name] = fn; } },
});

const button = { closest: (selector) => (selector === "[data-deck-track]" ? track : button) };
const next = () => listeners.click({ target: button });
const scrolled = Object.assign(new Element(), { closest: () => deck });

next();
assert.strictEqual(track.scrollLeft, -300);
assert.strictEqual(track.behavior, "smooth");
listeners.scroll({ target: scrolled });
assert.deepStrictEqual(dots.map((dot) => dot.on), [false, true, false]);
next();
calm = true;
next();
assert.strictEqual(track.scrollLeft, 0, "after the last card comes the first");
assert.strictEqual(track.behavior, "auto", "no sliding under reduced motion");
listeners.click({ target: { closest: () => null } });
console.log("home_deck.test.cjs ok");
