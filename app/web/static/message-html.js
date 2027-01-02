/* A staff message as its reader sees it: Telegram's tags drawn as real elements, its {variables} filled with samples.
   Elements are made one by one from a fixed list and words go in as text, so nothing typed can become markup of the page.
   Also the edits the writing bar makes to the text (message-editor.js). */
(function (root) {
  "use strict";

  // Telegram's names for a tag -> the element that shows it and its class.
  const SHOWN = {
    b: ["b"], strong: ["b"], i: ["i"], em: ["i"], u: ["u"], ins: ["u"], s: ["s"], strike: ["s"], del: ["s"],
    code: ["code"], pre: ["pre"], blockquote: ["blockquote"], a: ["span", "tg-link"],
    "tg-spoiler": ["span", "tg-spoiler"], "tg-emoji": ["span"], span: ["span", "tg-spoiler"],
  };
  const ENTITIES = { lt: "<", gt: ">", amp: "&", quot: '"', "#39": "'", nbsp: " " };
  const TAG = /<(\/?)([a-z][a-z0-9-]*)((?:\s+[a-z-]+(?:\s*=\s*(?:"[^"<>]*"|'[^'<>]*'))?)*)\s*>/gi;
  // These stand on lines of their own.
  const BLOCKS = ["blockquote", "pre"];
  const LINK_START = '<a href="https://">';
  const WRAPS = {
    bold: ["<b>", "</b>"],
    italic: ["<i>", "</i>"],
    code: ["<code>", "</code>"],
    quote: ["<blockquote>", "</blockquote>"],
    spoiler: ["<tg-spoiler>", "</tg-spoiler>"],
    link: [LINK_START, "</a>"],
  };

  function decode(text) {
    return text.replace(/&(lt|gt|amp|quot|#39|nbsp);/g, (_whole, name) => ENTITIES[name]);
  }

  /** ``text`` with its {variables} filled; one that is not known stays as it was typed. */
  function fill(text, samples) {
    return String(text || "").replace(/\{(\w+)\}/g, (whole, name) =>
      Object.prototype.hasOwnProperty.call(samples || {}, name) ? String(samples[name]) : whole);
  }

  function attribute(attrs, name) {
    const found = new RegExp("\\b" + name + "\\s*=\\s*(?:\"([^\"]*)\"|'([^']*)')", "i").exec(attrs);
    return found ? decode(found[1] === undefined ? found[2] : found[1]) : "";
  }

  /** The message as a tree: strings, and {tag, title, children}. A "<" that starts no known tag is a plain character. */
  function parse(html, samples) {
    const source = String(html || "").replace(/<br\s*\/?>/gi, "\n");
    const top = { tag: "", children: [] };
    const open = [top];
    let at = 0;
    const words = (text) => { if (text) open[open.length - 1].children.push(fill(decode(text), samples)); };
    for (const match of source.matchAll(TAG)) {
      const tag = match[2].toLowerCase();
      if (!Object.prototype.hasOwnProperty.call(SHOWN, tag)) continue;
      words(source.slice(at, match.index));
      at = match.index + match[0].length;
      if (!match[1]) {
        const node = { tag, title: tag === "a" ? fill(attribute(match[3], "href"), samples) : "", children: [] };
        open[open.length - 1].children.push(node);
        open.push(node);
        continue;
      }
      const from = open.map((node) => node.tag).lastIndexOf(tag);
      if (from > 0) open.length = from;
    }
    words(source.slice(at));
    return top.children;
  }

  /** The words alone. */
  function plainText(html, samples) {
    const read = (nodes) => nodes.map((node) => {
      if (typeof node === "string") return node;
      const inside = read(node.children);
      return BLOCKS.includes(node.tag) ? "\n" + inside + "\n" : inside;
    }).join("");
    return read(parse(html, samples));
  }

  /** Which way a field shows this text while it is written. Our customers read Persian, so it is right to left unless it
      has Latin words alone; a tag, a {variable} or an address is no word, and may not turn the text around. */
  function direction(html) {
    const words = String(html || "").replace(TAG, " ").replace(/\{\w*\}|\b(?:https?|tg):\/\/\S*/gi, " ");
    return /[a-z]/i.test(words) && !/[\u0590-\u08ff\ufb1d-\ufefc]/.test(words) ? "ltr" : "rtl";
  }

  function build(doc, nodes) {
    return nodes.map((node) => {
      if (typeof node === "string") return doc.createTextNode(node);
      const shown = SHOWN[node.tag];
      const el = doc.createElement(shown[0]);
      if (shown[1]) el.className = shown[1];
      if (node.title) el.title = node.title;
      el.append(...build(doc, node.children));
      return el;
    });
  }

  /** Draw the message in ``box``; true when it has words. */
  function draw(box, html, samples) {
    const nodes = parse(html, samples);
    box.replaceChildren(...build(box.ownerDocument, nodes));
    return Boolean(box.textContent.trim());
  }

  /** Wrap the selection in a tag, or take the tag off when it is already around it. Answers the new text and selection;
      a new link selects its address, which is what has to be typed next. */
  function toggle(value, start, end, kind) {
    const [before, after] = WRAPS[kind];
    const head = value.slice(0, start);
    const words = value.slice(start, end);
    const tail = value.slice(end);
    if (kind !== "link" && head.endsWith(before) && tail.startsWith(after)) {
      const from = start - before.length;
      return { value: head.slice(0, from) + words + tail.slice(after.length), start: from, end: from + words.length };
    }
    const inner = words || (kind === "link" ? "متن لینک" : "");
    const next = head + before + inner + after + tail;
    if (kind === "link") {
      const address = start + before.indexOf("https://");
      return { value: next, start: address, end: address + "https://".length };
    }
    return { value: next, start: start + before.length, end: start + before.length + inner.length };
  }

  const api = { fill, parse, plainText, direction, draw, toggle };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.MessageHtml = api;
})(typeof window !== "undefined" ? window : globalThis);
