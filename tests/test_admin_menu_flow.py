"""The owner's admin panel driven through the real bot: back buttons, one screen, titles."""

from __future__ import annotations

from tests.chat_sim import Shown
from tests.test_chat_screen import ADMIN_PANEL, _Flow


class _AdminFlow(_Flow):
    def panel(self) -> Shown:
        return [m for m in self.sim.telegram.visible() if m.from_bot and m.keyboard is None][-1]

    def title(self) -> str:
        return self.panel().text.splitlines()[0]

    def callbacks(self) -> list[str]:
        return [data for row in self.panel().inline for _text, data in row]

    async def press(self, data: str) -> None:
        self.assertIn(data, self.callbacks(), self.sim.screen())
        await self.sim._tap(self.panel(), data)

    async def open(self, *path: str) -> None:
        await self.sim.type(ADMIN_PANEL)
        for data in path:
            await self.press(data)

    async def back(self) -> None:
        backs = [data for row in self.panel().inline for text, data in row if "بازگشت" in text]
        self.assertTrue(backs, self.sim.screen())
        await self.press(backs[-1])


class BackButtonTests(_AdminFlow):
    async def assert_back_to(self, path: tuple[str, ...], parent_title: str) -> None:
        await self.open(*path)
        await self.back()
        self.assert_one_screen()
        self.assertIn(parent_title, self.title())

    async def test_every_report_returns_to_the_reports_screen(self) -> None:
        for leaf in ("adm:dash", "adm:reports:week", "fnl:v", "saud:l:0"):
            with self.subTest(leaf=leaf):
                await self.assert_back_to(("nv:adm:reports", leaf), "گزارش‌ها")

    async def test_the_command_center_returns_to_the_admin_home(self) -> None:
        await self.assert_back_to(("cmd:h",), "پنل ادمین")

    async def test_the_backup_screen_returns_to_its_settings_group(self) -> None:
        await self.assert_back_to(("nv:adm:settings", "adm:st:grp:system", "nv:adm:backup"), "سیستم و نگهداری")

    async def test_button_texts_return_to_the_appearance_screen(self) -> None:
        await self.assert_back_to(("nv:adm:settings", "adm:st:grp:bot", "adm:st:look", "adm:st:sec:labels"), "ظاهر و دکمه‌ها")

    async def test_grouped_sections_return_to_their_group(self) -> None:
        look = ("nv:adm:settings", "adm:st:grp:bot", "adm:st:look")
        await self.assert_back_to((*look, "adm:st:sub:menu:layout"), "ظاهر و دکمه‌ها")
        await self.assert_back_to(look, "ظاهر و متن‌ها")
        for group, section, title in (("sale", "pay", "فروش و پرداخت"), ("customer", "support", "مشتری و سرویس")):
            path = ("nv:adm:settings", f"adm:st:grp:{group}", f"adm:st:sec:{section}")
            await self.assert_back_to(path, title)
            await self.assert_back_to(path[:2], "تنظیمات")

    async def test_upkeep_screens_return_to_the_system_settings(self) -> None:
        for door in ("scl:h", "opg:h", "ssr:l:0", "srv:h"):
            with self.subTest(door=door):
                await self.assert_back_to(("nv:adm:settings", "adm:st:grp:system", door), "سیستم و نگهداری")

    async def test_settings_of_one_menu_return_to_that_menu(self) -> None:
        await self.assert_back_to(("nv:adm:resellers", "adm:st:sec:resellers"), "نمایندگان")
        await self.assert_back_to(("nv:adm:marketing", "adm:st:sub:loyalty:invite"), "تخفیف و جوایز")
        await self.assert_back_to(("nv:adm:settings", "adm:st:grp:customer", "qlk:v"), "مشتری و سرویس")
        await self.assert_back_to(("inb:l",), "پنل ادمین")

    async def test_buttons_of_earlier_menus_still_open_their_screen(self) -> None:
        for data, title in (
            ("adm:st:sec:loyalty", "باشگاه و دعوت"),
            ("adm:st:sub:loyalty:discount", "کد تخفیف"),
            ("nv:adm:loy:reftext", "دعوت"),
        ):
            with self.subTest(data=data):
                await self.open()
                await self.sim._tap(self.panel(), data)
                self.assertIn(title, self.panel().text)

    async def test_every_door_returns_to_the_admin_home(self) -> None:
        await self.sim.type(ADMIN_PANEL)
        doors = [data for data in self.callbacks() if data.startswith("nv:adm:")]
        self.assertEqual(len(doors), 9)
        for door in doors:
            with self.subTest(door=door):
                await self.assert_back_to((door,), "پنل ادمین")


class ScreenTextTests(_AdminFlow):
    async def test_the_home_shows_its_caption_under_the_title_and_today_below(self) -> None:
        await self.open()
        lines = self.panel().text.splitlines()
        self.assertIn("پنل ادمین", lines[0])
        self.assertEqual(lines[1], "یک بخش را انتخاب کنید.")
        self.assertIn("امروز", "\n".join(lines[2:]))

    async def test_user_behaviour_is_titled_like_its_button(self) -> None:
        await self.open("nv:adm:reports", "fnl:v")
        self.assertIn("🧭 رفتار کاربران", self.title())

    async def test_the_backup_screen_is_titled_like_its_button_and_has_no_empty_placeholder(self) -> None:
        await self.open("nv:adm:settings", "adm:st:grp:system", "nv:adm:backup")
        self.assertIn("بکاپ", self.title())
        self.assertIn("هنوز بکاپی ساخته نشده", self.panel().text)
        self.assertNotIn("adm:backup", self.callbacks())

    async def test_the_pasarguard_door_opens_without_pasarguard_access(self) -> None:
        await self.open("nv:adm:pg")
        self.assert_one_screen()
        self.assertIn("پاسارگارد", self.title())
        self.assertIn("پاسارگارد در دسترس نیست", self.panel().text)
        self.assertIn("cma:home:0", self.callbacks())


class NonOwnerTests(_AdminFlow):
    owner = False

    async def test_a_non_owner_cannot_open_the_pasarguard_door(self) -> None:
        welcome = [m for m in self.sim.telegram.visible() if m.from_bot][-1]
        await self.sim._tap(welcome, "nv:adm:pg")
        shown = "\n".join(m.text for m in self.sim.telegram.visible())
        self.assertNotIn("پاسارگارد", shown)
        self.assertNotIn("cma:home:0", [d for m in self.sim.telegram.visible() for row in m.inline for _t, d in row])
