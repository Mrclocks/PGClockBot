"""Small shared parts of the panel's pages: the one-line error, the figures of the home page, the colour of a kind of
work and the offer to install the panel."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader

from app.services.pwa import build_manifest

LONG = "اتصال به پاسارگارد قطع شد. آدرس پنل جواب نداد و بعد از سه بار تلاش کنار گذاشته شد، پس نشانی و پورت را در تنظیمات بررسی کنید."


def render(body: str, **values: object) -> str:
    from app.api.app import templates

    return templates.env.from_string(body).render(**values)


class ErrorNoticeTests(unittest.TestCase):
    def show(self, text: str) -> str:
        return render('{% from "macros.html" import error_flash %}{{ error_flash(text) }}', text=text)

    def test_a_short_error_is_one_plain_sentence(self) -> None:
        html = self.show("توکن اشتباه است.")
        self.assertIn("توکن اشتباه است.", html)
        self.assertNotIn("<details", html)

    def test_a_long_error_keeps_its_rest_behind_details(self) -> None:
        summary, rest = self.show(LONG).split("</summary>", 1)
        self.assertIn("اتصال به پاسارگارد قطع شد.", summary)
        self.assertIn("جزئیات", summary)
        self.assertIn("نشانی و پورت را در تنظیمات بررسی کنید.", rest)

    def test_hostile_text_is_escaped(self) -> None:
        self.assertNotIn("<script>", self.show("<script>alert(1)</script>. " + LONG))


class HomeFigureTests(unittest.TestCase):
    def test_a_figure_shows_today_the_week_and_a_line_of_seven_points(self) -> None:
        html = render('{% from "_home_widgets.html" import stat_card %}{{ stat_card("تمدید", 3, 9, [0, 0, 1, 2, 3, 0, 3]) }}')
        self.assertIn("<strong>۳</strong>", html)
        self.assertIn("این هفته: ۹", html)
        points = html.split('points="', 1)[1].split('"', 1)[0].split()
        self.assertEqual(len(points), 7)
        self.assertTrue(points[-1].startswith("0,"), "today stands at the left end")

    def test_a_figure_without_a_page_of_its_own_is_not_a_link(self) -> None:
        html = render('{% from "_home_widgets.html" import stat_card %}{{ stat_card("تمدید", 0, 0, []) }}')
        self.assertNotIn("<a ", html)
        self.assertNotIn("<svg", html)


class WorkColourTests(unittest.TestCase):
    def tile(self, **item: object) -> str:
        return render('{% from "_inbox_rows.html" import work_tile %}{{ work_tile(item) }}', item=SimpleNamespace(**item))

    def test_tickets_have_one_colour_wherever_they_are_listed(self) -> None:
        kinds = [self.tile(dismiss_key=key, icon="ticket", tone="warn") for key in ("ac:tickets", "ticket_alert")]
        self.assertIn("tile--blue", kinds[0])
        self.assertEqual(*kinds)

    def test_work_without_a_subject_is_coloured_by_how_urgent_it_is(self) -> None:
        self.assertIn("tile--red", self.tile(dismiss_key="payg_suspended", icon="payg", tone="err"))
        self.assertIn("tile--orange", self.tile(dismiss_key="customer_alerts_off", icon="alert", tone="warn"))


class InstallOfferTests(unittest.TestCase):
    def test_every_device_has_steps_and_all_of_them_start_hidden(self) -> None:
        env = Environment(loader=FileSystemLoader("app/web/templates"), autoescape=True)
        env.filters["num"] = str
        env.globals.update(csp_nonce="n", app_version="1")
        html = env.from_string('{% from "_install_hint.html" import install_card, install_window %}{{ install_card() }}{{ install_window() }}').render()
        for platform in ("ios", "android", "mac", "desktop"):
            self.assertIn(f'data-install-steps="{platform}" hidden', html)
        self.assertIn('aria-label="بستن پیشنهاد نصب"', html)

    def test_the_launch_screen_has_the_colour_of_the_chosen_theme(self) -> None:
        for theme, colour in (("light", "#f2f2f7"), ("dark", "#000000"), ("anything", "#000000")):
            with self.subTest(theme=theme):
                manifest = build_manifest({}, theme)
                self.assertEqual((manifest["background_color"], manifest["theme_color"]), (colour, colour))


if __name__ == "__main__":
    unittest.main()
