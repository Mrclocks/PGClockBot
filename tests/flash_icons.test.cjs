// The notice icon is drawn inside the page, once, in the notice's own shape.
const assert = require("node:assert/strict");
const { drawIcon, onMutations } = require("../app/web/static/flash-icons.js");

class Node {
  constructor(tag) { this.tagName = tag; this.nodeType = 1; this.children = []; this.attributes = {}; this.className = ""; this.ownerDocument = doc; }
  get classList() { return { contains: (name) => this.className.split(" ").includes(name) }; }
  get firstChild() { return this.children[0] || null; }
  setAttribute(name, value) { this.attributes[name] = value; }
  getAttribute(name) { return this.attributes[name] ?? null; }
  appendChild(node) { node.parent = this; this.children.push(node); }
  insertBefore(node, before) { node.parent = this; this.children.splice(before ? this.children.indexOf(before) : this.children.length, 0, node); }
  remove() { this.parent.children.splice(this.parent.children.indexOf(this), 1); }
  querySelectorAll(selector) {
    const name = selector.slice(1);
    return this.children.flatMap((child) => [...(child.classList.contains(name) ? [child] : []), ...child.querySelectorAll(selector)]);
  }
}
const doc = { createElement: (tag) => new Node(tag), createElementNS: (_ns, tag) => new Node(tag) };
function flash(tone) { const node = new Node("div"); node.className = `flash ${tone}`; node.appendChild(new Node("strong")); return node; }
const icons = (node) => node.children.filter((child) => child.className === "flash-ico");

const warn = flash("warn");
drawIcon(warn);
drawIcon(warn);
assert.equal(icons(warn).length, 1);
assert.equal(warn.children[0].className, "flash-ico");
assert.equal(warn.children[0].children[0].tagName, "svg");

// A notice whose kind changes gets the new shape, not a second icon.
warn.className = "flash err";
onMutations([{ target: warn, addedNodes: [] }]);
assert.equal(icons(warn).length, 1);
assert.equal(icons(warn)[0].getAttribute("data-flash-tone"), "err");

// A modal body loaded later brings its notices with it.
const body = new Node("div");
const late = flash("ok");
body.appendChild(late);
onMutations([{ target: new Node("div"), addedNodes: [body] }]);
assert.equal(icons(late).length, 1);

// An icon the template drew stays as it is; a notice without a kind gets the plain information mark.
const drawn = flash("warn");
const own = new Node("span");
own.className = "flash-ico";
drawn.insertBefore(own, drawn.firstChild);
drawIcon(drawn);
assert.deepEqual(icons(drawn), [own]);
const plain = flash("");
drawIcon(plain);
assert.equal(icons(plain).length, 1);
assert.equal(icons(plain)[0].getAttribute("data-flash-tone"), "info");
console.log("flash icons: ok");
