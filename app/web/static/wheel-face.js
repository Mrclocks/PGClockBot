/* The lucky wheel as it is drawn: the slices with their prizes, the bezel, the light and the pointer. One drawing for the Mini App,
   where it turns (miniapp/render.js), and for the panel, where the owner sees what the customer sees (_loyalty_wheel_panel.html).
   Its colours come from the page's stylesheet. */
(function (root) {
  "use strict";

  function esc(text) {
    return String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }

  // Neutral slices alternate with the panel's soft brand tint; an odd count ends on the grey third tone.
  const WHEEL_TONES = ["a", "b"];
  const WHEEL_LABEL_MAX = 14;
  const WHEEL_R = 90;

  /** A prize's name in the panel's digits, however the owner typed it: «100,000» is «۱۰۰٬۰۰۰» and «10%» is «۱۰٪». */
  function persianFigures(text) {
    return text.replace(/(\d),(?=\d)/g, "$1٬").replace(/(\d)\s?%/g, "$1٪").replace(/\d/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[d]);
  }

  function wheelLabel(text) {
    const chars = Array.from(persianFigures(String(text || "")));
    return chars.length > WHEEL_LABEL_MAX ? chars.slice(0, WHEEL_LABEL_MAX - 1).join("") + "…" : chars.join("");
  }

  /** Point on a circle of radius ``r`` at ``deg`` clockwise from the top. */
  function wheelPoint(deg, r) {
    const rad = (deg - 90) * Math.PI / 180;
    return `${(r * Math.cos(rad)).toFixed(2)} ${(r * Math.sin(rad)).toFixed(2)}`;
  }

  /** Tones round the wheel with no two neighbours alike, the last next to the first included. */
  function wheelTones(count) {
    const tones = Array.from({ length: count }, (_, i) => WHEEL_TONES[i % 2]);
    if (count > 1 && count % 2) tones[count - 1] = "c";
    return tones;
  }

  function wheelWedge(i, step, count) {
    if (count === 1) return `M0 ${-WHEEL_R} A${WHEEL_R} ${WHEEL_R} 0 1 1 0 ${WHEEL_R} A${WHEEL_R} ${WHEEL_R} 0 1 1 0 ${-WHEEL_R} Z`;
    const start = i * step;
    return `M0 0 L${wheelPoint(start, WHEEL_R)} A${WHEEL_R} ${WHEEL_R} 0 ${step > 180 ? 1 : 0} 1 ${wheelPoint(start + step, WHEEL_R)} Z`;
  }

  // Labels sit between the hub and the rim; a long one gets smaller type instead of running under the hub.
  const WHEEL_LABEL_FROM = 30;
  const WHEEL_LABEL_TO = WHEEL_R - 5;
  const WHEEL_LABEL_SIZE = 9;
  const WHEEL_LABEL_MIN = 6;
  // One type size for the whole wheel reads calmer; only a label that cannot fit at it gets smaller.
  const WHEEL_LABEL_SHARED_MIN = 8.5;

  // How wide Vazirmatn's bold letters run, in ems, measured and rounded up; every other letter takes WHEEL_LETTER_EM.
  const WHEEL_LETTER_WIDTHS = [[/\u200c/, 0], [/[\s\u0627\u0622\u0644\u06f1٬.,:|()]/, 0.34], [/[\u062f\u0630\u0631\u0632\u0698\u0648\u06f0]/, 0.46], [/[\u0633-\u0636کگ…WM]/, 0.9]];
  const WHEEL_LETTER_EM = 0.62;

  function wheelLabelEms(label) {
    return Array.from(label).reduce((sum, c) => {
      const known = WHEEL_LETTER_WIDTHS.find(([letters]) => letters.test(c));
      return sum + (known ? known[1] : WHEEL_LETTER_EM);
    }, 0);
  }

  /** Type size (disc units) that fits ``label`` along the radius and inside a slice of ``step`` degrees. */
  function wheelLabelSize(label, step) {
    const length = WHEEL_LABEL_TO - WHEEL_LABEL_FROM;
    const byLength = length / Math.max(1, wheelLabelEms(label));
    const byWidth = 2 * WHEEL_LABEL_FROM * Math.tan(Math.min(step, 90) * Math.PI / 360) * 1.1;
    return Math.max(WHEEL_LABEL_MIN, Math.min(WHEEL_LABEL_SIZE, byLength, byWidth));
  }

  function wheelLabelSvg(seg, mid, step, shared) {
    const label = wheelLabel(seg.label);
    const size = Math.min(shared, wheelLabelSize(label, step));
    // Along the radius; on the left half turned half a turn so no label is upside down.
    const flipped = mid > 180;
    const turn = (flipped ? mid + 90 : mid - 90).toFixed(2);
    const shift = ((flipped ? -1 : 1) * (WHEEL_LABEL_FROM + WHEEL_LABEL_TO) / 2).toFixed(2);
    return `<text class="wheel-label${seg.empty ? " is-empty" : ""}" transform="rotate(${turn}) translate(${shift} 0)"
      text-anchor="middle" dominant-baseline="central" font-size="${size.toFixed(1)}">${esc(label)}</text>`;
  }

  /** The turning part: the slices clockwise from the pointer at the top, in the server's prize order. */
  function wheelDiscSvg(segments, winId) {
    const step = 360 / segments.length;
    const tones = wheelTones(segments.length);
    const fitted = segments.map((seg) => wheelLabelSize(wheelLabel(seg.label), step));
    const shared = Math.max(WHEEL_LABEL_SHARED_MIN, Math.min(...fitted));
    const slices = segments.map((seg, i) => {
      const d = wheelWedge(i, step, segments.length);
      const win = winId != null && Number(seg.id) === Number(winId) ? `<path class="wheel-win" d="${d}"/>` : "";
      return `<g><path class="wheel-seg tone-${tones[i]}" d="${d}"/>${win}${wheelLabelSvg(seg, i * step + step / 2, step, shared)}</g>`;
    }).join("");
    return `<svg class="wheel-disc" data-wheel-disc viewBox="-100 -100 200 200" role="img" aria-label="گردونهٔ جایزه‌ها">
        <circle r="${WHEEL_R}" class="wheel-face"/>${slices}
      </svg>`;
  }

  /** What stays still around the turning disc: the shadow and bezel under it, and the light over it. */
  function wheelBaseSvg() {
    return `<svg class="wheel-base" viewBox="-100 -100 200 200" aria-hidden="true">
        <defs>
          <linearGradient id="wheel-bezel" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" class="wheel-bezel-top"/><stop offset="1" class="wheel-bezel-bottom"/></linearGradient>
          <filter id="wheel-blur" x="-20%" y="-20%" width="140%" height="140%"><feGaussianBlur stdDeviation="4"/></filter>
        </defs>
        <ellipse class="wheel-shadow" cx="0" cy="12" rx="88" ry="84" filter="url(#wheel-blur)"/>
        <circle r="96" class="wheel-bezel" fill="url(#wheel-bezel)"/>
        <circle r="${WHEEL_R + 2}" class="wheel-groove"/>
      </svg>`;
  }

  function wheelLightSvg() {
    return `<svg class="wheel-light" viewBox="-100 -100 200 200" aria-hidden="true">
        <defs>
          <radialGradient id="wheel-dome" cx="50%" cy="22%" r="78%">
            <stop offset="0" class="wheel-dome-in"/><stop offset="0.55" class="wheel-dome-mid"/><stop offset="1" class="wheel-dome-out"/></radialGradient>
        </defs>
        <circle r="${WHEEL_R}" fill="url(#wheel-dome)"/>
        <circle r="95.5" class="wheel-rim-light"/>
      </svg>`;
  }

  /** Everything of the wheel but its hub: ``segments`` are {id, label, empty} in prize order, ``winId`` the slice that glows. */
  function faceHtml(segments, winId) {
    return `${wheelBaseSvg()}${wheelDiscSvg(segments, winId)}${wheelLightSvg()}
      <svg class="wheel-pointer" viewBox="0 0 24 22" aria-hidden="true"><path d="M12 21 L3 5 Q2 2 5 2 H19 Q22 2 21 5 Z"/></svg>`;
  }

  const api = { faceHtml: faceHtml };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.PGWheel = api;

  if (typeof document === "undefined") return;
  document.querySelectorAll("[data-wheel-face]").forEach(function (box) {
    box.insertAdjacentHTML("afterbegin", faceHtml(JSON.parse(box.getAttribute("data-wheel-face"))));
  });
})(typeof window !== "undefined" ? window : globalThis);
