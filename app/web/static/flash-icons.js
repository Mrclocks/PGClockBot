/* Draws each notice's icon as an inline SVG. The CSS ::before icon is a background picture, which some mobile
   browsers leave blank; this covers server pages, modal bodies loaded later and notices built by scripts. */
(function () {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";
  const PATHS = {
    ok: ["M4 6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z", "M8 12.2l2.8 2.8L16.5 9"],
    warn: ["M12 4l9 16H3z", "M12 10v4M12 17h.01"],
    info: ["M3.5 12a8.5 8.5 0 1 0 17 0a8.5 8.5 0 1 0-17 0", "M12 11v5M12 8h.01"],
    err: ["M3.5 12a8.5 8.5 0 1 0 17 0a8.5 8.5 0 1 0-17 0", "M9 9l6 6M15 9l-6 6"],
  };

  function toneOf(flash) {
    return Object.keys(PATHS).find((tone) => flash.classList.contains(tone)) || "";
  }

  function buildIcon(doc, tone) {
    const box = doc.createElement("span");
    box.className = "flash-ico";
    box.setAttribute("aria-hidden", "true");
    box.setAttribute("data-flash-tone", tone);
    const svg = doc.createElementNS(SVG_NS, "svg");
    const attributes = {
      viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor",
      "stroke-width": "1.8", "stroke-linecap": "round", "stroke-linejoin": "round",
    };
    Object.keys(attributes).forEach((name) => svg.setAttribute(name, attributes[name]));
    PATHS[tone].forEach((d) => {
      const path = doc.createElementNS(SVG_NS, "path");
      path.setAttribute("d", d);
      svg.appendChild(path);
    });
    box.appendChild(svg);
    return box;
  }

  function drawIcon(flash) {
    const tone = toneOf(flash);
    const current = Array.from(flash.children).find((child) => child.classList.contains("flash-ico"));
    if (current) {
      const drawn = current.getAttribute("data-flash-tone");
      if (!drawn || drawn === tone) return;
      current.remove();
    }
    if (tone) flash.insertBefore(buildIcon(flash.ownerDocument, tone), flash.firstChild);
  }

  function drawWithin(node) {
    if (node.nodeType !== 1) return;
    if (node.classList.contains("flash")) drawIcon(node);
    node.querySelectorAll(".flash").forEach(drawIcon);
  }

  function onMutations(records) {
    records.forEach((record) => {
      if (record.target.nodeType === 1 && record.target.classList.contains("flash")) drawIcon(record.target);
      record.addedNodes.forEach(drawWithin);
    });
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { drawIcon, drawWithin, onMutations };
    return;
  }
  drawWithin(document.documentElement);
  new MutationObserver(onMutations).observe(document.documentElement, {
    childList: true, subtree: true, attributes: true, attributeFilter: ["class"],
  });
})();
