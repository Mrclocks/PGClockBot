"""Every update looks up a stored step by its key, with the oldest and the newest aiogram alike."""

from __future__ import annotations

import unittest
from dataclasses import fields
from types import SimpleNamespace

from aiogram.fsm.storage.base import StorageKey

from app.bot.state_storage import row_key


class RowKeyTests(unittest.TestCase):
    def test_the_installed_aiogram_gives_a_key(self) -> None:
        self.assertEqual(row_key(StorageKey(bot_id=1, chat_id=2, user_id=3)), "1:2:3:::default:")

    def test_an_aiogram_without_guests_names_the_same_step(self) -> None:
        known = {field.name for field in fields(StorageKey)} - {"is_guest"}
        key = StorageKey(bot_id=1, chat_id=2, user_id=3, thread_id=4)
        older = SimpleNamespace(**{name: getattr(key, name) for name in known})
        self.assertEqual(row_key(older), row_key(key))

    def test_a_guest_has_a_step_of_their_own(self) -> None:
        person = dict(bot_id=1, chat_id=2, user_id=3, thread_id=None, business_connection_id=None, destiny="default")
        names = {row_key(SimpleNamespace(**person, is_guest=is_guest)) for is_guest in (True, False)}
        self.assertEqual(len(names), 2)
