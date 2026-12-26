/* Draws each notice's icon as an inline SVG. The CSS ::before icon is a background picture, which some mobile
   browsers leave blank; this covers server pages, modal bodies loaded later and notices built by scripts. */
(function () {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";
  // Bare marks: the circle around them is the icon's own box.
  const PATHS = {
    ok: ["M5.5 12.5l4.5 4.5L18.5 8"],
    warn: ["M12 5v8.5M12 18.5h.01"],
    info: ["M12 11v8M12 5.5h.01"],
    err: ["M12 5v8.5M12 18.5h.01"],
  };

  function toneOf(flash) {
    return Object.keys(PATHS).find((tone) => flash.classList.contains(tone)) || "info";
  }

  function buildIcon(doc, tone) {
    const box = doc.createElement("span");
    box.className = "flash-ico";
    box.setAttribute("aria-hidden", "true");
    box.setAttribute("data-flash-tone", tone);
    const svg = doc.createElementNS(SVG_NS, "svg");
    const attributes = {
      viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor",
      "stroke-width": "2.6", "stroke-linecap": "round", "stroke-linejoin": "round",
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
    flash.insertBefore(buildIcon(flash.ownerDocument, tone), flash.firstChild);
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
  // For a message that is not a notice box: the same mark (settings-autosave.js, the upload answer of panel.js).
  window.panelFlashIcon = (tone) => buildIcon(document, tone);
  drawWithin(document.documentElement);
  new MutationObserver(onMutations).observe(document.documentElement, {
    childList: true, subtree: true, attributes: true, attributeFilter: ["class"],
  });
})();
