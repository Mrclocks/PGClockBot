"""The owner's category labels and add-on packs open from one audience's plan list and return to it."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from app.bot import staff_cancel
from app.bot.handlers import plan_catalog_manage as pcm
from app.bot.nav_inline import admin_plans_audience_hub_keyboard, admin_plans_audience_keyboard
from app.bot.plan_catalog_entries import OPEN_ADDONS_CALLBACK
from app.services.users import DEFAULT_SETTINGS

OWNER_STAFF = {"role": "owner", "reseller_id": None}


def _state() -> FSMContext:
    return FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))


def _callbacks(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row]


class PlanListButtonTests(unittest.TestCase):
    def test_each_plan_list_offers_its_own_catalog_and_the_hub_none(self) -> None:
        ui = dict(DEFAULT_SETTINGS)
        users = _callbacks(admin_plans_audience_keyboard("users", ui))
        resellers = _callbacks(admin_plans_audience_keyboard("resellers", ui))
        hub = _callbacks(admin_plans_audience_hub_keyboard(ui))
        self.assertIn("pcm:cat:in:users", users)
        self.assertIn(OPEN_ADDONS_CALLBACK, users)
        self.assertIn("pcm:cat:in:resellers", resellers)
        # Add-on packs extend a customer's service; reseller packs are reseller plans in that list.
        self.assertNotIn(OPEN_ADDONS_CALLBACK, resellers)
        self.assertFalse([data for data in hub if data.startswith("pcm:") or "adm_plans_categories" in data])


class _CatalogCase(unittest.IsolatedAsyncioTestCase):
    async def _open(self, opener, *, audience, is_reseller_bot: bool = False, state: FSMContext | None = None):
        state = state or _state()
        with (
            patch.object(pcm, "resolve_catalog_staff", AsyncMock(return_value=OWNER_STAFF)),
            patch("app.services.plan_categories.list_categories", AsyncMock(return_value=[])) as listed,
            patch("app.services.service_addons.list_packs", AsyncMock(return_value=[])),
            patch("app.services.users.get_all_settings", AsyncMock(return_value={})),
            patch("app.bot.nav_inline.present_inline_only", AsyncMock()) as shown,
        ):
            await opener(
                MagicMock(answer=AsyncMock()), MagicMock(), MagicMock(id=1), state,
                is_reseller_bot=is_reseller_bot, reseller_owner_id=7 if is_reseller_bot else None, audience=audience,
            )
        back = shown.await_args.kwargs["inline"].inline_keyboard[-1][0].callback_data
        return listed, back, state


class CategoryAudienceTests(_CatalogCase):
    async def test_each_list_shows_its_audience_and_returns_to_it(self) -> None:
        for audience in ("users", "resellers"):
            with self.subTest(audience=audience):
                listed, back, _state_ = await self._open(pcm.open_categories_manage, audience=audience)
                self.assertEqual(listed.await_args.kwargs["audience"], audience)
                self.assertEqual(back, f"nv:adm:plans:aud:{audience}")

    async def test_without_a_plan_list_the_categories_of_the_user_plans_show(self) -> None:
        listed, back, _state_ = await self._open(pcm.open_categories_manage, audience=None)
        self.assertEqual(listed.await_args.kwargs["audience"], "users")
        self.assertEqual(back, "nv:adm:plans:aud:users")

    async def test_a_forged_audience_falls_back_to_the_user_plans(self) -> None:
        listed, back, _state_ = await self._open(pcm.open_categories_manage, audience="admins")
        self.assertEqual(listed.await_args.kwargs["audience"], "users")
        self.assertEqual(back, "nv:adm:plans:aud:users")

    async def test_a_shop_bot_lists_only_its_own_kinds_each_with_its_own_back(self) -> None:
        for audience, shown, back_to in (
            ("resellers", "users", "pcm:back"), (None, "users", "pcm:back"), ("children", "children", "rkpk"),
        ):
            with self.subTest(audience=audience):
                listed, back, _state_ = await self._open(pcm.open_categories_manage, audience=audience, is_reseller_bot=True)
                self.assertEqual((listed.await_args.kwargs["audience"], back), (shown, back_to))

    async def test_the_main_bot_has_no_list_for_sub_representatives(self) -> None:
        listed, back, _state_ = await self._open(pcm.open_categories_manage, audience="children")
        self.assertEqual((listed.await_args.kwargs["audience"], back), ("users", "nv:adm:plans:aud:users"))

    async def test_a_later_refresh_keeps_the_list_it_was_opened_from(self) -> None:
        _listed, _back, state = await self._open(pcm.open_categories_manage, audience="resellers")
        self.assertEqual(await pcm.catalog_back(state), "nv:adm:plans:aud:resellers")
        # Reopened after a cancel, without naming the list again.
        listed, back, _state_ = await self._open(pcm.open_categories_manage, audience=pcm._KEEP, state=state)
        self.assertEqual(listed.await_args.kwargs["audience"], "resellers")
        self.assertEqual(back, "nv:adm:plans:aud:resellers")

    async def test_add_on_packs_return_to_the_user_plan_list(self) -> None:
        _listed, back, _state_ = await self._open(pcm.open_addons_manage, audience="users")
        self.assertEqual(back, "nv:adm:plans:aud:users")


class NewCategoryTests(unittest.IsolatedAsyncioTestCase):
    async def _name(self, *, audience: str | None) -> tuple[AsyncMock, MagicMock]:
        state = _state()
        await state.update_data(_pcm_surface="admin", _pcm_audience=audience)
        message = MagicMock(text="ویژه", entities=None, answer=AsyncMock())
        created = AsyncMock(return_value=MagicMock(name="cat", id=3))
        with (
            patch.object(pcm, "resolve_catalog_staff", AsyncMock(return_value=OWNER_STAFF)),
            patch.object(pcm, "staff_is_platform_admin", MagicMock(return_value=True)),
            patch.object(pcm, "finish_text_step", AsyncMock()),
            patch("app.services.plan_categories.create_category", created),
            patch("app.services.plan_categories.list_categories", AsyncMock(return_value=[])),
            patch("app.services.users.get_all_settings", AsyncMock(return_value={})),
        ):
            await pcm.pcm_cat_name_save(message, state, MagicMock(), MagicMock(id=1))
        return created, message

    async def test_a_label_added_from_a_plan_list_belongs_to_that_audience_without_asking(self) -> None:
        for audience in ("users", "resellers"):
            with self.subTest(audience=audience):
                created, message = await self._name(audience=audience)
                self.assertEqual(created.await_args.kwargs["audience"], audience)
                message.answer.assert_not_awaited()

    async def test_without_a_plan_list_a_new_category_is_for_the_user_plans(self) -> None:
        created, _message = await self._name(audience=None)
        self.assertEqual(created.await_args.kwargs["audience"], "users")


class CancelTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_reopens_the_list_the_prompt_came_from(self) -> None:
        for listed, opener in (("addon", "open_addons_manage"), ("cat", "open_categories_manage")):
            with self.subTest(listed=listed):
                state = _state()
                await state.update_data(_pcm_list=listed)

                async def run_panel(*_args, reopen_panel, **_kwargs):
                    await reopen_panel(MagicMock(), MagicMock(), MagicMock(), state)

                with (
                    patch.object(pcm, opener, AsyncMock()) as reopened,
                    patch("app.bot.nav_chrome.answer_staff_nav", AsyncMock(side_effect=run_panel)),
                ):
                    await staff_cancel.reopen_plan_catalog(MagicMock(), MagicMock(), MagicMock(), state)
                reopened.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
