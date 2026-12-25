"""Bots share one set of TLS settings and keep the answer types they already built."""

from __future__ import annotations

import gc
import json
import ssl
import unittest
import weakref
from unittest.mock import patch

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import GetChatMember, GetMyName
from aiogram.methods.base import Response

from app.services import outbound_proxy
from app.services.outbound_proxy import telegram_session

TOKEN = "123456:" + "A" * 35


def _tls_of(session: AiohttpSession) -> ssl.SSLContext | None:
    return session._connector_init.get("ssl")


class SharedTlsTests(unittest.IsolatedAsyncioTestCase):
    def test_every_direct_session_uses_the_same_verified_settings(self) -> None:
        contexts = {id(_tls_of(telegram_session())) for _ in range(5)}
        self.assertEqual(len(contexts), 1)
        shared = _tls_of(telegram_session())
        self.assertIs(shared.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(shared.check_hostname)
        self.assertEqual(shared.cert_store_stats(), _tls_of(AiohttpSession()).cert_store_stats())

    async def test_sessions_still_connect_and_close_on_their_own(self) -> None:
        first, second = telegram_session(), telegram_session()
        one, two = await first.create_session(), await second.create_session()
        self.assertIsNot(one.connector, two.connector)
        await first.close()
        self.assertFalse(two.closed)
        await second.close()

    def test_an_aiogram_without_these_options_still_gives_a_session(self) -> None:
        session = telegram_session()
        del session._connector_init
        session._share_tls()


class AnswerTypeTests(unittest.TestCase):
    def setUp(self) -> None:
        kept = patch.object(outbound_proxy, "_answer_types", {})
        kept.start()
        self.addCleanup(kept.stop)
        self.session = telegram_session()
        self.bot = Bot(TOKEN, session=self.session)

    def _answer(self, method: object, status: int = 200, **content: object) -> Response:
        return self.session.check_response(self.bot, method, status, json.dumps(content))

    def test_an_answer_type_is_built_once(self) -> None:
        built = weakref.ref(type(self._answer(GetMyName(), ok=True, result={"name": "shop"})))
        gc.collect()
        again = self._answer(GetMyName(), ok=True, result={"name": "shop"})
        self.assertIs(type(again), built())
        self.assertEqual(again.result.name, "shop")

    def test_answers_with_several_shapes_and_errors_are_read_as_before(self) -> None:
        user = {"id": 5, "is_bot": False, "first_name": "u"}
        method = GetChatMember(chat_id=1, user_id=5)
        for status, extra in (("left", {}), ("creator", {"is_anonymous": False})):
            answer = self._answer(method, ok=True, result={"status": status, "user": user, **extra})
            self.assertEqual((answer.result.status, answer.result.user.id), (status, 5))
        with self.assertRaises(TelegramForbiddenError):
            self._answer(method, status=403, ok=False, error_code=403, description="Forbidden")
