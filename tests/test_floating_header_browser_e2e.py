"""REAL browser E2E: the phone header is a row of separate floating glass shapes (DESIGN_SYSTEM.md §7).

On the dashboard the brand sits in a capsule as wide as its name and the search and action center are two
circles at the other end; a page with a title shows the back circle, the title capsule and the actions capsule
instead, without the search. Every shape uses the bottom bar's glass, the header box itself paints nothing, the
brand folds into its logo circle while the page scrolls down, and each shape carries the name that lets it turn
into the next page's shape on the same side.

The page is the real settings template with the stylesheets read from disk (no server, no scripts). The settings
page has a detail header (back and title); the dashboard is the same page with its title row left in the page.
"""

from __future__ import annotations

import base64
import re
import tempfile
import unittest
from pathlib import Path

from tests.test_delete_reason_browser_e2e import _launch
from tests.test_message_variables_entry import OWNER, _page

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "web" / "static"
PHONE = {"width": 390, "height": 844}
DOCK_H = 60
GAP = 8
LONG_BRAND = "فروشگاه اینترنت پرسرعت آسمان آبی و سرویس‌های ویژه"

# The markup page_header() renders for a primary action and «⋯» (macros.html), added to the settings header.
ACTIONS = """() => {
  const head = document.querySelector('.page-head');
  head.insertAdjacentHTML('beforeend',
    '<div class="page-head-actions">' +
      '<div class="page-more" id="page-more" data-page-more><button type="button" class="btn btn-ghost">برچسب</button></div>' +
      '<button type="button" class="btn">افزودن پلن</button>' +
      '<button type="button" class="page-more-btn" aria-label="گزینه‌های بیشتر" aria-expanded="false" ' +
        'aria-controls="page-more" data-page-more-toggle>⋯</button>' +
    '</div>');
}"""
BOX = """(sel) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  const cs = getComputedStyle(el);
  return { left: r.left, right: r.right, top: r.top, width: r.width, height: r.height, display: cs.display,
           visibility: cs.visibility, background: cs.backgroundColor, blur: cs.backdropFilter,
           shadow: cs.boxShadow, clip: cs.clipPath, name: cs.viewTransitionName, color: cs.color,
           border: cs.borderTopColor, radius: cs.borderTopLeftRadius };
}"""


GLASS_SHAPES = [".topbar-brand", ".topbar-inbox", ".topbar-search-glass", ".page-head .page-back",
                ".page-head .page-title", ".page-head-actions", ".bottom-dock-bar"]
# Brightest minus darkest pixel along a short row near the bottom of each visible shape, in a screenshot.
SPREAD = """async ([src, sels]) => {
  const img = new Image();
  img.src = src;
  await img.decode();
  const canvas = document.createElement('canvas');
  canvas.width = img.width;
  canvas.height = img.height;
  const ctx = canvas.getContext('2d');
  ctx.drawImage(img, 0, 0);
  const out = {};
  for (const sel of sels) {
    const el = document.querySelector(sel);
    if (!el || !el.checkVisibility()) continue;
    const r = el.getBoundingClientRect();
    const x0 = Math.round(r.left + r.width * 0.35), x1 = Math.round(r.left + r.width * 0.65);
    const row = ctx.getImageData(x0, Math.round(r.top + r.height * 0.85), Math.max(1, x1 - x0), 1).data;
    let lo = 255, hi = 0;
    for (let i = 0; i < row.length; i += 4) { lo = Math.min(lo, row[i]); hi = Math.max(hi, row[i]); }
    out[sel] = hi - lo;
  }
  return out;
}"""


# The brightest pixel inside the first element that matches, in a screenshot.
BRIGHTEST = """async ([src, sel]) => {
  const img = new Image();
  img.src = src;
  await img.decode();
  const canvas = document.createElement('canvas');
  canvas.width = img.width;
  canvas.height = img.height;
  const ctx = canvas.getContext('2d');
  ctx.drawImage(img, 0, 0);
  const r = document.querySelector(sel).getBoundingClientRect();
  const data = ctx.getImageData(Math.round(r.left), Math.round(r.top), Math.max(1, Math.round(r.width)),
                                Math.max(1, Math.round(r.height))).data;
  let hi = 0;
  for (let i = 0; i < data.length; i += 4) hi = Math.max(hi, Math.min(data[i], data[i + 1], data[i + 2]));
  return hi;
}"""


# Visible gaps in each section of the open menu: hairline to the title text, title to the icons, one row's names
# to the next row's icons, and the last names to the section's end.
MENU_GAPS = """() => [...document.querySelectorAll('.side-nav > .nav-section')]
  .filter((sec) => sec.getBoundingClientRect().height)
  .map((sec) => {
    const box = sec.getBoundingClientRect();
    const top = box.top + parseFloat(getComputedStyle(sec).borderTopWidth);
    const text = (el) => { const r = document.createRange(); r.selectNodeContents(el); return r.getBoundingClientRect(); };
    const title = text(sec.querySelector('.nav-label-toggle'));
    const rows = {};
    for (const tile of sec.querySelectorAll(':scope > .nav-item')) {
      const icon = tile.querySelector('.nav-ico').getBoundingClientRect();
      const row = rows[Math.round(icon.top)] || (rows[Math.round(icon.top)] = { icon: icon.top, names: 0 });
      row.names = Math.max(row.names, text(tile.querySelector('span')).bottom);
    }
    const sorted = Object.values(rows).sort((a, b) => a.icon - b.icon);
    const gaps = { hairline_to_title: title.top - top, title_to_icons: sorted[0].icon - title.bottom,
                   last_names_to_end: box.bottom - sorted[sorted.length - 1].names };
    sorted.slice(1).forEach((row, i) => { gaps['row_' + (i + 1)] = row.icon - sorted[i].names; });
    return gaps;
  })"""


# The open menu's top row (theme and help): 16 inside the sheet's edge above it and 16 to the hairline below it;
# the last section ends right on the foot's hairline (its own bottom space is in MENU_GAPS).
MENU_FRAME = """() => {
  const panel = document.querySelector('.side-panel');
  const inner = panel.getBoundingClientRect().top + parseFloat(getComputedStyle(panel).borderTopWidth);
  const row = document.querySelector('.side-panel > .side-theme').getBoundingClientRect();
  const nav = document.querySelector('.side-panel > .side-nav').getBoundingClientRect();
  const sections = [...document.querySelectorAll('.side-nav > .nav-section')].filter((s) => s.getBoundingClientRect().height);
  const foot = document.querySelector('.side-panel > .side-foot').getBoundingClientRect();
  return { above_top_row: Math.round(row.top - inner), below_top_row: Math.round(nav.top - row.bottom),
           above_foot: Math.round(foot.top - sections[sections.length - 1].getBoundingClientRect().bottom) };
}"""


# Space between a control's outer edge and the menu under it, and how far the menu's sides stand from the control's.
POPUP_GAP = """([control, menu]) => {
  const a = document.querySelector(control).getBoundingClientRect();
  const b = document.querySelector(menu).getBoundingClientRect();
  return { below: Math.round(b.top - a.bottom), start: Math.round(b.right - a.right), end: Math.round(b.left - a.left) };
}"""
# Shows a search results list with two hits, the way the search script fills it.
OPEN_RESULTS = """(id) => {
  const results = document.getElementById(id);
  results.innerHTML = '<a class="side-search-hit" href="#"><span class="side-search-label">پلن‌ها</span></a>'.repeat(2);
  results.hidden = false;
}"""


# The page's background colour (red channel), and the bottom 4 pixel rows of the screen under the bar's left end (where the
# folded menu × also sits) and its middle.
EDGE_ROWS = """async (src) => {
  const img = new Image();
  img.src = src;
  await img.decode();
  const canvas = document.createElement('canvas');
  canvas.width = img.width;
  canvas.height = img.height;
  const ctx = canvas.getContext('2d');
  ctx.drawImage(img, 0, 0);
  const grey = (x, y) => ctx.getImageData(x, y, 1, 1).data[0];
  const bar = document.querySelector('.bottom-dock').getBoundingClientRect();
  const edge = [];
  for (const x of [bar.left + 30, bar.left + bar.width / 2]) {
    for (let k = 1; k <= 4; k++) edge.push(grey(Math.round(x), img.height - k));
  }
  const probe = document.createElement('i');
  probe.style.color = getComputedStyle(document.body).backgroundColor;
  document.body.append(probe);
  const page = Number(getComputedStyle(probe).color.match(/[\d.]+/)[0]);
  probe.remove();
  return { page, edge };
}"""


# A stand-in for window.visualViewport: the area left visible above an on-screen keyboard, moved by the test.
FAKE_VIEWPORT = """() => {
  const target = new EventTarget();
  target.offsetTop = 0;
  target.height = window.innerHeight;
  target.move = (top, height) => {
    target.offsetTop = top;
    target.height = height;
    target.dispatchEvent(new Event('scroll'));
  };
  Object.defineProperty(window, 'visualViewport', { value: target, configurable: true });
  window.__viewport = target;
}"""


def _alpha(color: str) -> float:
    match = re.match(r"rgba?\(([^)]*)\)|color\(srgb ([^)]*)\)", color)
    if not match:
        raise AssertionError(f"not a colour: {color}")
    parts = re.split(r"[\s,/]+", (match.group(1) or match.group(2)).strip())
    return float(parts[3]) if len(parts) > 3 else 1.0


class FloatingHeaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        cls._sync_playwright = staticmethod(sync_playwright)

    def _html(self, *, theme: str, dashboard: bool) -> str:
        html = _page("settings.html", "/settings", OWNER, query=b"tab=general", tabs=[], tab="general",
                     is_panel_settings=True, env_values={})
        html = html.replace('data-theme="dark"', f'data-theme="{theme}"', 1)
        if dashboard:
            html = html.replace('data-page-head="capsule"', 'data-page-head="flow"')
        html = re.sub(r'href="/static/([\w.-]+\.css)[^"]*"', lambda m: f'href="{(STATIC / m.group(1)).as_uri()}"', html)
        return re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.S)

    def _run(self, probe, *, theme: str = "dark", dashboard: bool = True, motion: str = "reduce", viewport=None):
        """Open the page on a phone and return ``probe(page)``; transitions are off unless ``motion`` allows them."""
        with tempfile.TemporaryDirectory() as tmp:
            page_file = Path(tmp) / "page.html"
            page_file.write_text(self._html(theme=theme, dashboard=dashboard), encoding="utf-8")
            with self._sync_playwright() as playwright:
                browser = _launch(playwright)
                try:
                    page = browser.new_page(viewport=viewport or PHONE, reduced_motion=motion)
                    page.goto(page_file.as_uri())
                    page.wait_for_timeout(150)
                    return probe(page)
                finally:
                    browser.close()

    def test_dashboard_header_is_a_brand_capsule_and_two_circles(self) -> None:
        def probe(page):
            return {sel: page.evaluate(BOX, sel) for sel in
                    (".topbar", ".topbar-brand", ".topbar-inbox", ".topbar-search-glass", ".bottom-dock-bar")}

        got = self._run(probe)
        header, brand, inbox, search = got[".topbar"], got[".topbar-brand"], got[".topbar-inbox"], got[".topbar-search-glass"]
        for name, shape in (("brand", brand), ("inbox", inbox), ("search", search)):
            self.assertEqual(shape["height"], DOCK_H, f"{name} keeps the header height")
            self.assertEqual(shape["top"], header["top"], f"{name} sits on the header line")
        for name, circle in (("inbox", inbox), ("search", search)):
            self.assertEqual(circle["width"], DOCK_H, f"{name} is a circle")
            self.assertEqual(circle["radius"], "50%")
        self.assertEqual(search["right"], header["right"])
        self.assertEqual(inbox["right"], search["left"] - GAP)
        self.assertEqual(brand["left"], header["left"])
        self.assertLess(brand["width"], header["width"] / 2, "the brand capsule hugs a short name")
        # The header box paints nothing: each shape blurs the page itself.
        self.assertEqual(_alpha(header["background"]), 0)
        self.assertEqual(header["blur"], "none")
        self.assertEqual(header["shadow"], "none")

    def test_the_header_box_paints_nothing_in_the_light_theme_either(self) -> None:
        # A light-theme rule once gave the header box the glass, which showed as a frame around the shapes over the
        # open menu's dim.
        for dashboard in (True, False):
            header = self._run(lambda page: page.evaluate(BOX, ".topbar"), theme="light", dashboard=dashboard)
            self.assertEqual(_alpha(header["background"]), 0, f"dashboard={dashboard}")
            self.assertEqual(header["blur"], "none")

    def test_the_open_menu_has_the_bars_glass_and_one_16_rhythm(self) -> None:
        def probe(page):
            page.evaluate("() => { document.body.classList.add('nav-open');"
                          " document.getElementById('sidebar').classList.add('open'); }")
            page.wait_for_timeout(600)
            return (page.evaluate(BOX, ".side-panel"), page.evaluate(BOX, ".bottom-dock-bar"), page.evaluate(MENU_GAPS),
                    page.evaluate(MENU_FRAME))

        for theme in ("dark", "light"):
            panel, bar, sections, frame = self._run(probe, theme=theme)
            self.assertEqual(panel["background"], bar["background"], f"{theme}: same glass as the bar")
            self.assertEqual(frame, {"above_top_row": 16, "below_top_row": 16, "above_foot": 0}, theme)
            self.assertTrue(sections, "the menu has sections")
            for gaps in sections:
                for name, value in gaps.items():
                    self.assertAlmostEqual(value, 16, delta=2, msg=f"{theme}: {name} in {gaps}")

    def test_menus_open_8_below_their_control_and_flush_with_its_sides(self) -> None:
        # One rule for every menu (DESIGN_SYSTEM.md §4): 8 under the control's outer edge, as wide as the control.
        # The theme menu sat on its button in the phone menu and 12 under it on desktop; the search results were
        # 11 and 7 under the field and 1 past its sides.
        def probe(page, phone):
            if phone:
                page.evaluate("() => { document.body.classList.add('nav-open');"
                              " document.getElementById('sidebar').classList.add('open'); }")
                page.wait_for_timeout(600)
            page.evaluate("() => { document.querySelector('.side-theme-menu').hidden = false; }")
            page.evaluate(OPEN_RESULTS, "panel-search-results-top" if phone else "panel-search-results")
            field = ".topbar .topbar-search" if phone else ".side .side-search"
            results = "#panel-search-results-top" if phone else "#panel-search-results"
            return {"theme": page.evaluate(POPUP_GAP, ["#theme-toggle", ".side-theme-menu"]),
                    "search": page.evaluate(POPUP_GAP, [field, results])}

        for phone, viewport in ((True, PHONE), (False, {"width": 1440, "height": 900})):
            got = self._run(lambda page, phone=phone: probe(page, phone), viewport=viewport)
            for name, gap in got.items():
                self.assertEqual(gap, {"below": 8, "start": 0, "end": 0}, f"phone={phone}: {name}")

    def test_the_open_search_stays_on_the_visible_area_while_the_keyboard_is_up(self) -> None:
        # iOS keeps fixed boxes on the page's frame while the reader scrolls the area visible above the keyboard,
        # so the open search used to scroll away. A stand-in visualViewport (the same interface Safari offers)
        # plays the keyboard: 420 visible pixels, scrolled 300 down the frame.
        def probe(page):
            page.evaluate(FAKE_VIEWPORT)
            page.add_script_tag(path=str(STATIC / "header-motion.js"))
            page.focus("#panel-search-input-top")
            page.evaluate(OPEN_RESULTS, "panel-search-results-top")
            page.evaluate("() => window.__viewport.move(300, 420)")
            page.wait_for_timeout(100)
            pinned = page.evaluate(BOX, ".topbar")
            results = page.evaluate("() => getComputedStyle(document.getElementById('panel-search-results-top')).maxHeight")
            page.evaluate("() => document.activeElement.blur()")
            page.evaluate("() => window.__viewport.move(0, 844)")
            page.wait_for_timeout(100)
            return pinned, results, page.evaluate(BOX, ".topbar")

        pinned, results, closed = self._run(probe)
        self.assertEqual(pinned["top"], 16 + 300, "the header rides 300 down, on the visible area's top")
        self.assertEqual(results, f"{420 - (16 + DOCK_H) - 8 - 16}px", "the results fit above the keyboard")
        self.assertEqual(closed["top"], 16, "closed, the header is back on the frame")

    def test_no_shadow_reaches_the_bottom_edge_of_the_screen(self) -> None:
        # Safari 26 samples the strip along the screen's bottom edge for its toolbar; a bar shadow reaching it turned
        # the toolbar solid grey, with the bar and with the menu's ×. The edge stays the page's own colour.
        def probe(page, menu):
            page.add_style_tag(content=".main{visibility:hidden}")
            if menu:
                page.evaluate("() => { document.body.classList.add('nav-open');"
                              " document.getElementById('sidebar').classList.add('open'); }")
                page.add_style_tag(content=".side-backdrop{display:none!important}")
            page.wait_for_timeout(700)
            shot = "data:image/png;base64," + base64.b64encode(page.screenshot()).decode()
            return page.evaluate(EDGE_ROWS, shot)

        for theme in ("light", "dark"):
            for menu in (False, True):
                rows = self._run(lambda page, menu=menu: probe(page, menu), theme=theme)
                self.assertEqual(rows["edge"], [rows["page"]] * len(rows["edge"]), f"{theme}, menu={menu}: {rows}")

    def test_the_folded_brand_keeps_a_whole_circle_edge(self) -> None:
        def probe(page):
            page.evaluate("() => document.documentElement.classList.add('hdr-folded')")
            page.wait_for_timeout(50)
            return (page.evaluate("() => { const cs = getComputedStyle(document.querySelector('.topbar-brand'), '::after');"
                                  " return { opacity: cs.opacity, border: cs.borderTopWidth, width: cs.width,"
                                  " radius: cs.borderTopLeftRadius, clip: cs.clipPath }; }"),
                    page.evaluate(BOX, ".topbar-brand"))

        # One whole ring draws the circle's edge; the capsule's own edge, which would leave the right half bare and
        # run into the circle at the top and bottom, steps aside.
        ring, brand = self._run(probe)
        self.assertEqual(ring, {"opacity": "1", "border": "1px", "width": f"{DOCK_H}px", "radius": "50%", "clip": "none"})
        self.assertEqual(_alpha(brand["border"]), 0)

    def test_a_page_about_to_be_pictured_wears_solid_glass_equal_to_the_live_glass_over_the_page(self) -> None:
        # Moving shapes wear the colour the live glass has over the bare page, so nothing changes when the live
        # glass comes back after a page transition.
        def probe(page):
            live = page.screenshot(clip={"x": 30, "y": 40, "width": 1, "height": 1})
            page.evaluate("() => document.documentElement.classList.add('hdr-swapping')")
            page.wait_for_timeout(50)
            shot = page.screenshot(clip={"x": 30, "y": 40, "width": 1, "height": 1})
            return live, shot, page.evaluate(BOX, ".topbar-brand"), page.evaluate(BOX, ".bottom-dock-bar")

        for theme in ("dark", "light"):
            live, swapping, brand, bar = self._run(probe, theme=theme, motion="no-preference")
            # The bottom bar is pictured inside the page's own picture, which Safari takes without the blur: it wears
            # the same solid glass, or it would be see-through for the whole transition.
            for name, box in (("brand", brand), ("bar", bar)):
                self.assertEqual(_alpha(box["background"]), 1, f"{theme}: {name} opaque while pictured")
                self.assertEqual(box["blur"], "none", f"{theme}: {name}")
            self.assertEqual(brand["background"], bar["background"], theme)
            self.assertEqual(live, swapping, f"{theme}: the same colour as the live glass at the top of the page")

    def test_every_shape_uses_the_bottom_bars_glass_in_both_themes(self) -> None:
        for theme in ("dark", "light"):
            got = self._run(lambda page: {sel: page.evaluate(BOX, sel) for sel in
                                          (".topbar-brand", ".topbar-inbox", ".topbar-search-glass", ".bottom-dock-bar")},
                            theme=theme)
            bar = got[".bottom-dock-bar"]
            self.assertAlmostEqual(_alpha(bar["background"]), 0.52, places=2, msg=f"{theme}: bar glass")
            for sel in (".topbar-brand", ".topbar-inbox", ".topbar-search-glass"):
                self.assertEqual(got[sel]["background"], bar["background"], f"{theme}: {sel} glass")
                self.assertEqual(got[sel]["blur"], bar["blur"], f"{theme}: {sel} blur")
                self.assertNotEqual(got[sel]["blur"], "none")

    def test_reduced_transparency_makes_the_shared_glass_almost_solid(self) -> None:
        def probe(page):
            cdp = page.context.new_cdp_session(page)
            cdp.send("Emulation.setEmulatedMedia",
                     {"features": [{"name": "prefers-reduced-transparency", "value": "reduce"}]})
            return page.evaluate(BOX, ".topbar-brand"), page.evaluate(BOX, ".bottom-dock-bar")

        for theme in ("dark", "light"):
            brand, bar = self._run(probe, theme=theme)
            self.assertAlmostEqual(_alpha(bar["background"]), 0.92, places=2, msg=theme)
            self.assertEqual(brand["background"], bar["background"], theme)

    def test_a_long_brand_grows_up_to_the_circles_and_is_cut_with_an_ellipsis(self) -> None:
        def probe(page):
            page.evaluate("(t) => { document.querySelector('.topbar-brand strong').textContent = t; }", LONG_BRAND)
            name = page.evaluate("() => { const s = document.querySelector('.topbar-brand strong');"
                                 " return { scroll: s.scrollWidth, client: s.clientWidth,"
                                 " overflow: getComputedStyle(s).textOverflow }; }")
            return page.evaluate(BOX, ".topbar-brand"), page.evaluate(BOX, ".topbar-inbox"), name

        brand, inbox, name = self._run(probe)
        self.assertEqual(brand["right"], inbox["left"] - GAP)
        self.assertGreater(name["scroll"], name["client"])
        self.assertEqual(name["overflow"], "ellipsis")

    def test_a_page_with_a_title_has_no_search_and_its_shapes_float_apart(self) -> None:
        def probe(page):
            page.evaluate(ACTIONS)
            return {sel: page.evaluate(BOX, sel) for sel in
                    (".topbar", ".topbar-search", ".topbar-search-glass", ".topbar-brand", ".topbar-inbox",
                     ".page-head .page-back", ".page-head .page-title", ".page-head-actions")}

        got = self._run(probe, dashboard=False)
        for sel in (".topbar-search", ".topbar-search-glass", ".topbar-brand", ".topbar-inbox"):
            self.assertEqual(got[sel]["display"], "none", f"{sel} is the dashboard's")
        header, back, title, actions = got[".topbar"], got[".page-head .page-back"], got[".page-head .page-title"], got[".page-head-actions"]
        self.assertEqual((back["right"], back["width"], back["height"]), (header["right"], DOCK_H, DOCK_H))
        self.assertEqual(title["right"], back["left"] - GAP)
        self.assertEqual(title["height"], DOCK_H)
        self.assertEqual(actions["left"], header["left"])
        self.assertEqual(actions["height"], DOCK_H)

    def test_the_primary_action_is_tinted_and_the_more_menu_still_hangs_from_the_screen(self) -> None:
        def probe(page):
            page.evaluate(ACTIONS)
            primary = page.evaluate("() => { const b = document.querySelector('.page-head-actions > .btn');"
                                    " const cs = getComputedStyle(b); return { bg: cs.backgroundColor,"
                                    " border: cs.borderTopColor, color: cs.color }; }")
            tint = page.evaluate("() => { const p = document.createElement('i'); p.style.color = 'var(--accent-soft)';"
                                 " document.body.append(p); return getComputedStyle(p).color; }")
            page.evaluate("() => document.querySelector('.page-more').classList.add('is-open')")
            menu = page.evaluate(BOX, ".page-more")
            return primary, tint, page.evaluate(BOX, ".page-head-actions"), menu, page.evaluate(BOX, ".topbar")

        primary, tint, capsule, menu, header = self._run(probe, dashboard=False)
        self.assertEqual(primary["bg"], tint)
        self.assertEqual(_alpha(primary["border"]), 0)
        self.assertNotEqual(capsule["blur"], "none", "the capsule carries its own glass")
        # The menu hangs 8 under the capsule's corner, inside the screen.
        self.assertEqual(menu["top"], header["top"] + DOCK_H + GAP)
        self.assertEqual(menu["left"], header["left"])
        self.assertLessEqual(menu["right"], PHONE["width"])

    def test_scrolling_folds_the_brand_into_its_logo_circle(self) -> None:
        def probe(page):
            page.evaluate("() => document.documentElement.classList.add('hdr-folded')")
            page.wait_for_timeout(50)
            brand = page.evaluate(BOX, ".topbar-brand")
            text = page.evaluate("() => getComputedStyle(document.querySelector('.topbar-brand-text')).opacity")
            visible = page.evaluate("() => { const b = document.querySelector('.topbar-brand').getBoundingClientRect();"
                                    " const hit = document.elementFromPoint(b.left + 30, b.top + 30);"
                                    " const past = document.elementFromPoint(b.left + 90, b.top + 30);"
                                    " return { logo: !!hit.closest('.topbar-brand'),"
                                    " past: !!(past && past.closest('.topbar-brand')) }; }")
            shadow = page.evaluate("() => getComputedStyle(document.querySelector('.topbar'), '::before').opacity")
            return brand, text, visible, shadow

        brand, text, visible, shadow = self._run(probe)
        self.assertIn("round 30px", brand["clip"])
        self.assertEqual(text, "0")
        self.assertTrue(visible["logo"], "the logo circle stays tappable")
        self.assertFalse(visible["past"], "the folded part neither shows nor takes taps")
        self.assertEqual(shadow, "1", "the folded circle keeps a shadow of its own")

    def test_keyboard_focus_opens_the_folded_brand_so_its_focus_ring_shows(self) -> None:
        def probe(page):
            page.evaluate("() => document.documentElement.classList.add('hdr-folded')")
            page.evaluate("() => document.querySelector('.topbar-brand').focus({ focusVisible: true })")
            page.wait_for_timeout(50)
            return (page.evaluate("() => document.activeElement.matches('.topbar-brand:focus-visible')"),
                    page.evaluate(BOX, ".topbar-brand"),
                    page.evaluate("() => getComputedStyle(document.querySelector('.topbar-brand-text')).opacity"))

        focused, brand, text = self._run(probe)
        self.assertTrue(focused)
        self.assertNotIn("round 30px", brand["clip"])
        self.assertEqual(text, "1")

    def test_the_loading_clock_dims_the_page_but_not_the_header_or_the_bar(self) -> None:
        # While the next page loads, the header and the bar stay as bright as before, so a page transition starts
        # from a clean header; only the page under them is dimmed.
        targets = (".topbar-brand strong", ".bottom-dock-label", "#page-probe")

        def brightness(page):
            shot = "data:image/png;base64," + base64.b64encode(page.screenshot()).decode()
            return {sel: page.evaluate(BRIGHTEST, [shot, sel]) for sel in targets}

        def probe(page):
            page.evaluate("() => document.querySelector('.main-body').insertAdjacentHTML('afterbegin',"
                          " '<div id=\"page-probe\" style=\"height:40px;background:#fff\"></div>')")
            before = brightness(page)
            page.evaluate("() => { document.getElementById('panel-nav-clock').hidden = false; }")
            page.wait_for_timeout(50)
            return before, brightness(page)

        before, during = self._run(probe, theme="dark")
        for sel in (".topbar-brand strong", ".bottom-dock-label"):
            self.assertLessEqual(abs(during[sel] - before[sel]), 4, f"{sel} stays above the loading clock")
        self.assertLess(during["#page-probe"], before["#page-probe"] - 60, "the page itself is dimmed")

    def test_the_open_search_is_glass_and_the_other_shapes_step_aside(self) -> None:
        def probe(page):
            page.focus("#panel-search-input-top")
            page.wait_for_timeout(400)
            return {sel: page.evaluate(BOX, sel) for sel in
                    (".topbar .topbar-search", ".topbar-brand", ".topbar-inbox", ".topbar-search-glass", ".bottom-dock-bar")}

        got = self._run(probe)
        field = got[".topbar .topbar-search"]
        self.assertEqual(field["background"], got[".bottom-dock-bar"]["background"])
        self.assertNotEqual(field["blur"], "none")
        self.assertEqual(got[".topbar-brand"]["visibility"], "hidden")
        self.assertEqual(got[".topbar-inbox"]["visibility"], "hidden")

    def test_every_glass_shape_still_blurs_the_page_while_it_carries_a_transition_name(self) -> None:
        # A named element stops the glass of anything inside it from blurring the page, so only shapes that hold
        # their glass themselves may be named. Hard stripes under the header must reach every shape as a blur.
        def spreads(page):
            page.add_style_tag(content='body::after{content:"";position:fixed;inset:0;z-index:1;pointer-events:none;'
                                       'background:repeating-linear-gradient(90deg,#000 0 3px,#fff 3px 6px)}')
            page.evaluate(ACTIONS) if page.query_selector('.page-head[data-page-head="capsule"]') else None
            page.wait_for_timeout(100)
            shot = "data:image/png;base64," + base64.b64encode(page.screenshot()).decode()
            return page.evaluate(SPREAD, [shot, GLASS_SHAPES])

        for dashboard in (True, False):
            got = self._run(spreads, dashboard=dashboard, motion="no-preference")
            self.assertTrue(got, "shapes were measured")
            for sel, spread in got.items():
                self.assertLess(spread, 40, f"{sel} shows the stripes through its glass")

    def test_each_side_carries_one_transition_name_on_every_kind_of_page(self) -> None:
        def names(page):
            found = page.evaluate("() => [...document.querySelectorAll('*')].filter((el) => el.checkVisibility()"
                                  " && !['none', 'root'].includes(getComputedStyle(el).viewTransitionName))"
                                  ".map((el) => getComputedStyle(el).viewTransitionName)")
            return sorted(found)

        dashboard = self._run(names, motion="no-preference")
        detail = self._run(lambda page: (page.evaluate(ACTIONS), names(page))[1], dashboard=False, motion="no-preference")
        # The bottom bar is never named: iOS Safari could leave a named capsule halfway up the screen afterwards.
        self.assertEqual(dashboard, ["hdr-actions", "hdr-inbox", "hdr-search", "hdr-title"])
        self.assertEqual(detail, ["hdr-actions", "hdr-back", "hdr-title"])
        # Reduced motion keeps plain page changes: nothing is named.
        self.assertEqual(self._run(names), [])


if __name__ == "__main__":
    unittest.main()
