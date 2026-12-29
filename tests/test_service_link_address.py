"""A saved link follows the panel's subscription address and keeps the token its customer already uses."""

from __future__ import annotations

import unittest

from app.db.models import BotUser, UserService
from app.services.service_link_address import LinkMove, link_address, link_at_panel_address, save_link_moves
from tests.postgres_support import PostgresTestCase

SAVED = "https://sub.example/sub/MINE"


def record(url: str) -> dict:
    return {"id": 1, "username": "a", "subscription_url": url}


class LinkAddressTests(unittest.TestCase):
    def test_a_new_domain_port_or_path_moves_the_link_with_its_own_token(self) -> None:
        for panel_url, expected in (
            ("https://new.example/sub/FRESH", "https://new.example/sub/MINE"),
            ("https://sub.example:2096/sub/FRESH", "https://sub.example:2096/sub/MINE"),
            ("https://sub.example/xyz/FRESH", "https://sub.example/xyz/MINE"),
        ):
            with self.subTest(panel_url=panel_url):
                self.assertEqual(link_at_panel_address(SAVED, record(panel_url)), expected)

    def test_a_new_token_alone_changes_nothing(self) -> None:
        self.assertIsNone(link_at_panel_address(SAVED, record("https://SUB.example/sub/FRESH")))

    def test_the_random_part_of_a_wildcard_domain_is_not_a_new_address(self) -> None:
        saved = "https://0123456789abcdef.example.com/sub/MINE"
        self.assertIsNone(link_at_panel_address(saved, record("https://fedcba9876543210.example.com/sub/FRESH")))
        self.assertEqual(
            link_at_panel_address(saved, record("https://fedcba9876543210.example.net/sub/FRESH")),
            "https://fedcba9876543210.example.net/sub/MINE",
        )

    def test_a_working_link_never_moves_to_an_address_only_the_server_can_open(self) -> None:
        for host in ("127.0.0.1:8000", "localhost:8000", "172.17.0.2", "[::1]:8000", "pasarguard:8000"):
            with self.subTest(host=host):
                self.assertIsNone(link_at_panel_address(SAVED, record(f"http://{host}/sub/FRESH")))

    def test_a_record_or_a_saved_link_that_cannot_be_read_changes_nothing(self) -> None:
        for saved, answer in (
            (SAVED, None), (SAVED, {"id": 1}), (SAVED, record("")), (SAVED, record("vless://x@h:1")),
            (None, record("https://new.example/sub/F")), ("vless://x@h:1", record("https://new.example/sub/F")),
        ):
            with self.subTest(saved=saved, answer=answer):
                self.assertIsNone(link_at_panel_address(saved, answer))

    def test_the_address_has_no_token(self) -> None:
        self.assertEqual(link_address("https://Sub.Example:2096/sub/SECRET"), "https://sub.example:2096/sub")


class SaveLinkMovesTests(PostgresTestCase):
    async def test_a_link_changed_meanwhile_is_not_overwritten(self) -> None:
        async with self.Session() as session:
            session.add(BotUser(id=1, telegram_id=1, referral_code="u"))
            await session.flush()
            session.add_all([
                UserService(id=1, bot_user_id=1, pg_user_id=1, pg_username="a", subscription_url=SAVED),
                UserService(id=2, bot_user_id=1, pg_user_id=2, pg_username="b", subscription_url="https://sub.example/sub/RESET"),
            ])
            await session.commit()
            moves = [LinkMove(i, SAVED, "https://new.example/sub/MINE") for i in (1, 2)]
            self.assertEqual(await save_link_moves(session, moves), 1)
            await session.commit()
        async with self.Session() as session:
            urls = [(await session.get(UserService, i)).subscription_url for i in (1, 2)]
        self.assertEqual(urls, ["https://new.example/sub/MINE", "https://sub.example/sub/RESET"])


if __name__ == "__main__":
    unittest.main()
