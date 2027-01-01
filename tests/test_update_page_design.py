"""The panel update page: one version card whose colour and buttons follow the update state, and a changelog card.

The card is brand-coloured with the new version while an update waits, a clock that fills while it runs, green with the
installed version when the panel is up to date, orange when it cannot update here, and red after a failed run whose
reason stands under the card. The changelog shows each note's topic with an icon, without its PR numbers; past the first five notes the rest wait behind «همهٔ تغییرها».
"""

from __future__ import annotations

import re
import unittest
from html.parser import HTMLParser

from app.services.release_notes import note_icon, split_release_note
from tests.test_message_variables_entry import OWNER, _page

CHANNELS = [{"id": "main", "label": "پایدار"}, {"id": "dev", "label": "توسعه"}]


class _Elements(HTMLParser):
    """Attributes and text of every element that has an id, and the rows of the changelog."""

    def __init__(self) -> None:
        super().__init__()
        self.by_id: dict[str, dict[str, str | None]] = {}
        self.text: dict[str, str] = {}
        self.rows: list[dict[str, str | None]] = []
        self.stages: list[str | None] = []
        self.html = ""
        self._open: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        if found.get("id"):
            self.by_id[found["id"]] = found
            self.text[found["id"]] = ""
            self._open.append(found["id"])
        if "upd-note-row" in (found.get("class") or ""):
            self.rows.append(found)
        if "data-step" in found:
            self.stages.append(found["data-state"])

    def handle_data(self, data: str) -> None:
        for element_id in self._open:
            self.text[element_id] += data

    def handle_endtag(self, tag: str) -> None:
        if self._open and tag in {"button", "span", "strong", "small", "b", "h2"}:
            self._open.pop()


def _notes(count: int, topic: str = "تمدید") -> list[str]:
    return [f"{topic}: تغییر شمارهٔ {n} (#{100 + n})" for n in range(count)]


REVISION_AHEAD = {
    "checked": True, "blocked": True, "db_revision": "0152_x", "tone": "err", "label": "آپدیت این کانال بلاک شد",
    "message": "دیتابیس روی مایگریشن دیگری است.",
}


def render_update(
    *, available: bool, state: str = "idle", notes: list[str] | None = None, step_key: str | None = None,
    message: str = "نصب وابستگی‌ها", preflight: dict[str, object] | None = None,
) -> _Elements:
    from app.services.release_notes import changelog_for_update_page

    remote = "0.9.1" if available else "0.9.0"
    changelog = changelog_for_update_page(local="0.9.0", remote=remote, remote_notes={"0.9.1": notes or _notes(2)})
    html = _page(
        "settings.html", "/settings", OWNER, query=b"tab=update", tabs=[], tab="update", is_panel_settings=True,
        update_info={"update_available": available, "remote_version": remote, "checked": True, "label": ""},
        status={"state": state, "percent": 40, "step": "نصب وابستگی‌ها", "message": message, "step_key": step_key, "to_version": remote},
        local_version="0.9.0", can_start_update=available and (preflight or {}).get("tone", "warn") == "warn", changelog=changelog, update_channels=CHANNELS,
        update_channel="main", update_channel_label="پایدار", migration_preflight=preflight or {},
    )
    parsed = _Elements()
    parsed.html = html
    parsed.feed(html)
    return parsed


class VersionCardTests(unittest.TestCase):
    def test_an_available_update_shows_old_to_new_in_the_brand_colour_with_one_install_button(self) -> None:
        page = render_update(available=True)
        self.assertEqual(page.by_id["upd-hero"]["data-tone"], "brand")
        self.assertNotIn("hidden", page.by_id["upd-local-box"])
        self.assertIn("0.9.1", page.text["upd-remote-ver"])
        self.assertNotIn("hidden", page.by_id["upd-start"])
        self.assertIn("نصب", page.text["upd-start"])
        self.assertNotIn("hidden", page.by_id["upd-idle-note"])

    def test_an_up_to_date_panel_is_green_with_only_the_installed_version_and_no_install_button(self) -> None:
        page = render_update(available=False)
        self.assertEqual(page.by_id["upd-hero"]["data-tone"], "ok")
        self.assertIn("hidden", page.by_id["upd-local-box"])
        self.assertIn("0.9.0", page.text["upd-remote-ver"])
        self.assertIn("hidden", page.by_id["upd-start"])
        self.assertIn("روی آخرین نسخه", page.text["upd-state-label"])

    def test_a_running_update_shows_its_step_and_progress(self) -> None:
        page = render_update(available=True, state="running")
        self.assertEqual(page.by_id["upd-hero"]["data-tone"], "brand")
        self.assertEqual(page.by_id["upd-fill"]["aria-valuenow"], "40")
        self.assertIn("نصب وابستگی‌ها", page.text["upd-step"])
        self.assertIn("۴۰", page.text["upd-percent"])
        self.assertIn("disabled", page.by_id["upd-start"])

    def test_the_stages_follow_the_step_the_server_reports(self) -> None:
        for step, expected in {
            "fetch": ["now", "next", "next", "next"], "backup": ["done", "now", "next", "next"],
            "pull": ["done", "done", "now", "next"], "restart": ["done", "done", "done", "now"],
        }.items():
            with self.subTest(step=step):
                self.assertEqual(render_update(available=True, state="running", step_key=step).stages, expected)

    def test_a_failed_update_has_one_red_piece_also_when_only_the_restart_is_left(self) -> None:
        for step, expected in {
            "backup": ["done", "stop", "next", "next"], "restart": ["done", "done", "done", "stop"], "done": ["done", "done", "done", "stop"],
        }.items():
            with self.subTest(step=step):
                bar = render_update(available=True, state="error", step_key=step).html.split('id="upd-fill"')[1].split("</div>")[0]
                self.assertEqual(re.findall(r'data-state="(\w+)"', bar), expected)

    def test_a_long_failure_waits_behind_details_under_the_card(self) -> None:
        page = render_update(available=True, state="error", message="آپدیت ناموفق بود؛ کد قبلی برگردانده شد. <b>x</b>")
        notice = page.html.split('id="upd-version-flash"')[1].split("</section>")[0]
        self.assertNotIn("hidden", page.by_id["upd-version-flash"])
        self.assertIn("<span data-head>آپدیت ناموفق بود</span>", notice)
        self.assertIn("کد قبلی برگردانده شد. &lt;b&gt;x", notice)

    def test_a_channel_behind_the_database_is_orange_and_offers_the_other_channel(self) -> None:
        page = render_update(available=True, preflight=REVISION_AHEAD)
        self.assertEqual(page.by_id["upd-hero"]["data-tone"], "warn")
        self.assertIn("hidden", page.by_id["upd-start"])
        self.assertNotIn("hidden", page.by_id["upd-go-dev"])
        self.assertNotIn("hidden", page.by_id["upd-migration-flash"])
        self.assertIn("hidden", page.by_id["upd-version-flash"], "the reason is told once")

    def test_a_block_that_no_channel_solves_does_not_offer_one(self) -> None:
        page = render_update(available=True, preflight={"blocked": True, "label": "دیتابیس پشتیبانی نمی‌شود", "message": "x"})
        self.assertIn("hidden", page.by_id["upd-go-dev"])

    def test_a_failed_update_turns_the_card_red_and_offers_a_retry(self) -> None:
        page = render_update(available=True, state="error")
        self.assertEqual(page.by_id["upd-hero"]["data-tone"], "err")
        self.assertIn("تلاش دوباره", page.text["upd-start"])
        self.assertNotIn("disabled", page.by_id["upd-start"])

    def test_the_channel_is_a_two_option_capsule_over_the_saved_choice(self) -> None:
        page = render_update(available=False)
        self.assertIn("hidden", page.by_id["upd-channel"])
        self.assertEqual(page.by_id["upd-channel-seg"]["role"], "radiogroup")


class ChangelogCardTests(unittest.TestCase):
    def test_notes_past_the_first_five_wait_behind_show_all(self) -> None:
        page = render_update(available=True, notes=_notes(7))
        self.assertEqual(len(page.rows), 7)
        self.assertEqual([("hidden" in row) for row in page.rows], [False] * 5 + [True] * 2)
        self.assertNotIn("hidden", page.by_id["upd-changelog-more"])
        self.assertIn("۷", page.text["upd-changelog-count"])

    def test_a_short_changelog_has_no_show_all_button(self) -> None:
        page = render_update(available=True, notes=_notes(3))
        self.assertIn("hidden", page.by_id["upd-changelog-more"])

    def test_fixes_and_security_notes_get_their_own_tag_colour(self) -> None:
        page = render_update(available=True, notes=["رفع اشکال: الف", "امنیت: ب", "تمدید: ج"])
        self.assertEqual([row["data-tone"] for row in page.rows], ["fix", "security", "topic"])

    def test_each_topic_has_the_icon_of_its_part(self) -> None:
        topics = {"رفع اشکال": "tools", "امنیت": "shield", "ربات مالک": "bot", "مینی‌اپ فروشگاه": "phone", "چیز تازه": "spark"}
        self.assertEqual({topic: note_icon(topic) for topic in topics}, topics)

    def test_note_text_is_escaped(self) -> None:
        page = render_update(available=True, notes=["<b>تگ</b>: <img src=x onerror=alert(1)>"])
        self.assertNotIn("<img src=x", page.html)
        self.assertNotIn("<b>تگ</b>", page.html)
        self.assertIn("&lt;img src=x", page.html)


class SplitReleaseNoteTests(unittest.TestCase):
    def test_topic_text_and_pr_numbers_are_split(self) -> None:
        self.assertEqual(split_release_note("پنل: فرم‌ها (#1878 تا #1886، #1889)")["text"], "فرم‌ها")
        item = split_release_note("ربات: ویرایش متن پیام‌ها (#1465، #1471)")
        self.assertEqual(item, {"topic": "ربات", "text": "ویرایش متن پیام‌ها", "tone": "topic"})

    def test_a_note_without_topic_or_numbers_stays_whole(self) -> None:
        item = split_release_note("ریستور commit 0e76d630")
        self.assertEqual(item, {"topic": "", "text": "ریستور commit 0e76d630", "tone": "topic"})

    def test_brackets_in_the_middle_are_kept_in_the_text(self) -> None:
        item = split_release_note("ریستور: commit 0659eee (dev پیش از #1492 تا #1503)")
        self.assertIn("(dev پیش از #1492 تا #1503)", item["text"])

    def test_fix_and_security_topics_have_their_own_tone(self) -> None:
        self.assertEqual(split_release_note("رفع اشکال: x")["tone"], "fix")
        self.assertEqual(split_release_note("امنیت: x")["tone"], "security")


if __name__ == "__main__":
    unittest.main()
