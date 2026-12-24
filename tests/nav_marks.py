"""What the desktop sidebar marks as open: the area by colour, and exactly one page as the current one."""

from __future__ import annotations

import re
import unittest


def assert_area_page_open(case: unittest.TestCase, html: str, area: str, page: str) -> None:
    """``area`` is the open area, and the only current page of the sidebar is its row ``page``."""
    case.assertIn(f'<a class="area-item is-active has-page" href="{area}" aria-current="true">', html)
    menu = html.split('<nav class="area-nav"', 1)[1].split("</nav>", 1)[0]
    case.assertEqual(re.findall(r'href="([^"]+)" aria-current="page"', menu), [page])
