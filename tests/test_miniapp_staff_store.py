"""The shop's own pages in the Mini App: whose plans, codes, discounts and messages they are, who may change them, and
that one window makes one of each."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import select, update

from app.db.models import (
    BotUser,
    BroadcastChange,
    BroadcastLog,
    BroadcastMessage,
    CatalogDiscount,
    ChargeCode,
    Plan,
    ResellerProfile,
    ShopStaffAction,
)
from app.services.broadcast_media import delete_upload
from app.services.guide_media import MAX_PHOTO_BYTES
from app.services.home_shortcuts import load_home_shortcuts
from app.services.miniapp_shop import PLATFORM_SCOPE, SHOP_ROUTES
from app.services.miniapp_staff import mini_staff
from app.services.miniapp_staff_actor import desk_staff
from tests.test_miniapp_staff_customers import ADMIN, CUSTOMER, KEY, OTHER_OWNER, OWNER, PLAIN_OWNER, MiniAppStaffCase

PAGES = ("plans", "gift-codes", "discounts", "broadcasts", "broadcasts/audience?segment=all")
CODE = {"kind": "wallet", "value": "5000", "key": KEY}
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64
DISCOUNT = {"title": "Winter", "kind": "percent", "value": "10", "scope": "fixed", "hours": "24", "key": "c" * 32}


class StaffStoreCase(MiniAppStaffCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.queue = patch("app.services.miniapp_broadcast.shop_can_send_broadcast", AsyncMock(return_value=True))
        self.bot = patch("app.services.shop_broadcast.shop_can_send_broadcast", AsyncMock(return_value=True))
        for item in (self.queue, self.bot):
            item.start()
            self.addCleanup(item.stop)

    async def ok(self, path: str, **body) -> bool:
        answer = await self.post(path, **body)
        self.assertEqual(answer.status_code, 200, f"{path}: {answer.text}")
        return answer.json()["changed"]

    async def plan(self) -> Plan:
        return await self.session.get(Plan, 50, populate_existing=True)

    async def actions(self) -> list[tuple[str, int | None, int | None]]:
        columns = (ShopStaffAction.action, ShopStaffAction.shop_id, ShopStaffAction.target_id)
        return [tuple(row) for row in await self.session.execute(select(*columns).order_by(ShopStaffAction.id))]


class AccessTests(StaffStoreCase):
    async def test_a_person_without_the_right_opens_and_changes_nothing(self) -> None:
        self.caller = PLAIN_OWNER
        for path in (*PAGES, "nodes", "resellers", f"resellers/{OWNER}"):
            with self.subTest(path=path):
                self.assertEqual((await self.get(path)).status_code, 403)
        for path, body in {
            "plans/50": {"price": "1"}, "plans/50/switch": {"on": False}, "plans/50/copy": {"key": KEY}, "gift-codes": CODE,
            "gift-codes/1/switch": {"on": True}, "discounts": DISCOUNT, "discounts/1/stop": {}, "broadcasts": {"text": "x", "segment": "all", "key": KEY},
            "broadcasts/1/stop": {}, "broadcasts/1/take-back": {}, "nodes/1/reconnect": {}, "store/switches/mt": {"on": True},
        }.items():
            with self.subTest(path=path):
                self.assertEqual((await self.post(path, **body)).status_code, 403)
        self.assertEqual((await self.get("store")).json(), {"counts": {}, "broadcast": False, "nodes": False, "switches": []})

    async def test_a_shops_owner_sees_and_changes_only_their_own_shop(self) -> None:
        self.assertTrue(await self.ok("gift-codes", **CODE))
        self.assertTrue(await self.ok("discounts", **DISCOUNT))
        code = await self.session.scalar(select(ChargeCode.id))
        discount = await self.session.scalar(select(CatalogDiscount.id))
        for caller in (OTHER_OWNER, ADMIN):
            self.caller = caller
            with self.subTest(caller=caller):
                for page in ("plans", "gift-codes", "discounts"):
                    self.assertEqual(await self.ids(page), [], page)
                for path, body in {
                    "plans/50": {"price": "1"}, "plans/50/switch": {"on": False}, "plans/50/copy": {"key": "b" * 32},
                    f"gift-codes/{code}/switch": {"on": False}, f"discounts/{discount}/stop": {},
                }.items():
                    self.assertEqual((await self.post(path, **body)).status_code, 404, path)
        self.assertEqual(((await self.plan()).price, (await self.plan()).is_active), (100_000, True))
        self.assertTrue(await self.session.scalar(select(ChargeCode.is_active)))

    async def test_a_window_opened_long_ago_changes_nothing(self) -> None:
        self.launched = int(time.time()) - 2 * 3600
        self.assertEqual((await self.get("plans")).status_code, 200)
        for path, body in {"plans/50/switch": {"on": False}, "gift-codes": CODE, "discounts": DISCOUNT, "store/switches/mt": {"on": True}}.items():
            self.assertEqual((await self.post(path, **body)).status_code, 403, path)
        self.assertTrue((await self.plan()).is_active)

    async def test_a_shops_own_bot_opens_its_pages_but_not_the_platforms(self) -> None:
        shop = {"store", "plans", "gift-codes", "discounts", "broadcasts", "children", "shortcuts"}
        self.assertLessEqual({f"/api/mini/staff/{name}" for name in shop}, set(SHOP_ROUTES))
        for name in ("nodes", "resellers", "nodes/{node_id}/reconnect", "resellers/{reseller_id}"):
            self.assertNotIn(f"/api/mini/staff/{name}", SHOP_ROUTES)


class CountTests(StaffStoreCase):
    async def test_only_what_is_on_sale_is_counted(self) -> None:
        before = (await self.get("store")).json()["counts"]
        past = datetime.now(timezone.utc) - timedelta(days=1)
        self.session.add_all([
            Plan(name="On", price=1, duration_days=1, data_limit_gb=1, is_active=True, owner_reseller_id=OWNER),
            Plan(name="Off", price=1, duration_days=1, data_limit_gb=1, is_active=False, owner_reseller_id=OWNER),
            Plan(name="Try", price=0, duration_days=1, data_limit_gb=1, is_active=True, is_trial=True, owner_reseller_id=OWNER),
            ChargeCode(code="ON", amount=1, reseller_id=OWNER), ChargeCode(code="OFF", amount=1, is_active=False, reseller_id=OWNER),
            ChargeCode(code="PAST", amount=1, expires_at=past, reseller_id=OWNER),
        ])
        await self.session.commit()
        after = (await self.get("store")).json()["counts"]
        self.assertEqual((after["plans"] - before["plans"], after["gifts"] - before["gifts"]), (1, 1))


class PlanTests(StaffStoreCase):
    async def test_an_edit_saves_the_given_fields_and_is_recorded(self) -> None:
        self.assertTrue(await self.ok("plans/50", price="۱۲۰٬۰۰۰", sort="4"))
        plan = await self.plan()
        self.assertEqual((plan.price, plan.sort_order, plan.name), (120_000, 4, "Month"))
        self.assertEqual(await self.actions(), [("plan_edit", OWNER, 50)])

    async def test_a_wrong_field_saves_none_of_them(self) -> None:
        for fields in ({"price": "90000", "days": "abc"}, {"price": "-1"}, {"name": " ", "price": "5"}):
            with self.subTest(fields=fields):
                self.assertEqual((await self.post("plans/50", **fields)).status_code, 400)
        plan = await self.plan()
        self.assertEqual((plan.price, plan.name, await self.actions()), (100_000, "Month", []))

    async def test_a_plan_is_turned_off_once_and_copied_once(self) -> None:
        self.assertEqual([await self.ok("plans/50/switch", on=False) for _ in range(2)], [True, False])
        self.assertFalse((await self.plan()).is_active)
        self.assertEqual([await self.ok("plans/50/copy", key=KEY) for _ in range(2)], [True, False])
        copy = await self.session.scalar(select(Plan.id).where(Plan.id != 50))
        made = await self.session.get(Plan, copy)
        self.assertEqual((made.owner_reseller_id, made.price, made.is_active), (OWNER, 100_000, False))
        self.assertEqual(await self.actions(), [("plan_off", OWNER, 50), ("plan_copy", OWNER, copy)])


class OfferTests(StaffStoreCase):
    async def test_one_window_makes_one_code_and_an_empty_limit_is_no_limit(self) -> None:
        self.assertEqual([await self.ok("gift-codes", **CODE) for _ in range(2)], [True, False])
        self.assertEqual(await self.count(ChargeCode), 1)
        item = (await self.get("gift-codes")).json()["items"][0]
        self.assertEqual((item["amount"], item["max_uses"], item["ends_at"], item["state"]), (5000, None, None, ""))
        self.assertTrue(await self.ok(f"gift-codes/{item['id']}/switch", on=False))
        self.assertEqual((await self.get("gift-codes")).json()["items"][0]["state"], "خاموش")

    async def test_numbers_out_of_range_are_refused(self) -> None:
        for bad in ({"value": "0"}, {"kind": "discount", "value": "101"}, {"max_uses": "-1"}, {"days": "1.5"}):
            with self.subTest(bad=bad):
                self.assertEqual((await self.post("gift-codes", **{**CODE, **bad})).status_code, 400)
        for bad in ({"value": "101"}, {"hours": "x"}, {"title": ""}, {"scope": "plan"}):
            with self.subTest(bad=bad):
                self.assertEqual((await self.post("discounts", **{**DISCOUNT, **bad})).status_code, 400)
        self.assertEqual((await self.count(ChargeCode), await self.count(CatalogDiscount)), (0, 0))

    async def test_a_discount_starts_once_and_stops_once(self) -> None:
        self.assertEqual([await self.ok("discounts", **DISCOUNT) for _ in range(2)], [True, False])
        item = (await self.get("discounts")).json()["items"][0]
        self.assertEqual((item["title"], item["value"], item["on"]), ("Winter", 10, True))
        self.assertEqual((await self.get("store")).json()["counts"]["discounts"], 1)
        self.assertEqual([await self.ok(f"discounts/{item['id']}/stop") for _ in range(2)], [True, False])
        self.assertFalse((await self.get("discounts")).json()["items"][0]["on"])
        self.assertEqual([name for name, _shop, _target in await self.actions()], ["discount_create", "discount_stop"])

    async def test_a_discount_for_another_shops_plan_is_refused(self) -> None:
        self.session.add(Plan(id=51, name="Theirs", price=1, duration_days=1, owner_reseller_id=OTHER_OWNER, is_active=True))
        await self.session.commit()
        self.assertEqual((await self.post("discounts", **{**DISCOUNT, "scope": "plan", "target": 51})).status_code, 400)
        self.assertEqual(await self.count(CatalogDiscount), 0)


class BroadcastTests(StaffStoreCase):
    async def test_a_message_is_queued_once_for_this_shops_people_only(self) -> None:
        self.assertEqual((await self.get("broadcasts/audience?segment=all")).json(), {"count": 1})
        body = {"text": "سلام <b>تو</b>", "segment": "all", "key": KEY}
        self.assertEqual([await self.ok("broadcasts", **body) for _ in range(2)], [True, False])
        self.assertEqual(await self.count(BroadcastLog), 1)
        item = (await self.get("broadcasts")).json()["items"][0]
        self.assertEqual((item["text"], item["active"]), ("سلام تو", True))
        self.caller = OTHER_OWNER
        self.assertEqual(await self.ids("broadcasts"), [])
        self.assertFalse(await self.ok(f"broadcasts/{item['id']}/stop"))
        self.caller = OWNER
        self.assertEqual([await self.ok(f"broadcasts/{item['id']}/stop") for _ in range(2)], [True, False])

    async def test_a_sent_message_is_taken_back_by_its_own_shop_only(self) -> None:
        await self.ok("broadcasts", text="سلام", segment="all", key=KEY)
        log = await self.session.scalar(select(BroadcastLog))
        log.status = "done"
        self.session.add(BroadcastMessage(broadcast_id=log.id, user_id=OWNER, chat_id=1, message_id=2))
        await self.session.commit()
        self.assertEqual((await self.get("broadcasts")).json()["items"][0]["reachable"], 1)
        self.caller = OTHER_OWNER
        self.assertEqual((await self.post(f"broadcasts/{log.id}/take-back")).status_code, 400)
        self.assertEqual(await self.count(BroadcastChange), 0)
        self.caller = OWNER
        self.assertEqual((await self.post(f"broadcasts/{log.id}/take-back")).json(), {"chats": 1})
        self.assertEqual((await self.get("broadcasts")).json()["items"][0]["reachable"], 0)

    async def upload(self, data: bytes) -> httpx.Response:
        return await self.client.post("/api/mini/staff/broadcasts/photo", content=data, headers={**self._headers(), "content-type": "image/jpeg"})

    @contextmanager
    def media_folder(self) -> Iterator[Path]:
        with tempfile.TemporaryDirectory() as folder, patch("app.services.broadcast_media.BROADCAST_MEDIA_DIR", Path(folder)):
            yield Path(folder)

    async def test_a_photo_and_buttons_go_with_the_message_once(self) -> None:
        with self.media_folder():
            name = (await self.upload(JPEG)).json()["photo"]
            body = {"text": "", "segment": "all", "key": KEY, "photo": name, "buttons": ["shop", "wallet"]}
            self.assertTrue(await self.ok("broadcasts", **body))
            delete_upload(name, shop_id=OWNER)
            self.assertFalse(await self.ok("broadcasts", **body), "a repeat after the photo went out")
        log = await self.session.scalar(select(BroadcastLog))
        self.assertEqual((log.media_kind, log.media_file), ("photo", name))
        self.assertEqual([item["t"] for item in json.loads(log.buttons)], ["shop", "wallet"])

    async def test_a_photo_of_another_shop_or_a_made_up_name_is_refused(self) -> None:
        with self.media_folder():
            name = (await self.upload(JPEG)).json()["photo"]
            self.caller = OTHER_OWNER
            for photo in (name, "../../.env", "a" * 32 + ".jpg", "a" * 32 + ".mp4"):
                answer = await self.post("broadcasts", text="x", segment="all", key=KEY, photo=photo)
                self.assertEqual(answer.status_code, 400, photo)
        self.assertEqual(await self.count(BroadcastLog), 0)

    async def test_only_a_photo_is_stored_and_only_for_who_may_send(self) -> None:
        with self.media_folder() as folder:
            for data in (b"", b"%PDF-1.7", b"\x00\x00\x00\x18ftypmp42" + b"0" * 32, JPEG + b"0" * MAX_PHOTO_BYTES):
                self.assertEqual((await self.upload(data)).status_code, 400, data[:12])
            self.caller = PLAIN_OWNER
            self.assertEqual((await self.upload(JPEG)).status_code, 403)
            self.assertEqual([path for path in folder.rglob("*") if path.is_file()], [])

    async def test_a_button_outside_the_offered_screens_is_refused(self) -> None:
        offered = [button["id"] for button in (await self.get("broadcasts")).json()["buttons"]]
        self.assertIn("shop", offered)
        for buttons in (["link"], ["renew"], ["plan"], ["nope"]):
            answer = await self.post("broadcasts", text="x", segment="all", key=KEY, buttons=buttons)
            self.assertEqual(answer.status_code, 400, buttons)
        self.assertEqual((await self.post("broadcasts", text="x", segment="all", key=KEY, buttons=["shop"] * 5)).status_code, 422)
        self.assertEqual(await self.count(BroadcastLog), 0)

    async def test_an_empty_message_or_an_unknown_group_is_refused(self) -> None:
        for body in ({"text": "  ", "segment": "all"}, {"text": "x", "segment": "nobody"}):
            self.assertEqual((await self.post("broadcasts", key=KEY, **body)).status_code, 400)
        self.assertEqual(await self.count(BroadcastLog), 0)


class SwitchTests(StaffStoreCase):
    async def test_a_switch_changes_this_shop_only_and_asks_before_a_dangerous_one(self) -> None:
        page = (await self.get("store")).json()
        maintenance = next(s for s in page["switches"] if s["code"] == "mt")
        self.assertFalse(maintenance["on"])
        self.assertTrue(maintenance["ask"])
        self.assertEqual([await self.ok("store/switches/mt", on=True) for _ in range(2)], [True, False])
        self.assertTrue(next(s for s in (await self.get("store")).json()["switches"] if s["code"] == "mt")["on"])
        self.caller = OTHER_OWNER
        self.assertFalse(next(s for s in (await self.get("store")).json()["switches"] if s["code"] == "mt")["on"])


class NodeTests(StaffStoreCase):
    def _panel(self, **calls):
        self.caller = ADMIN
        return patch("app.services.miniapp_nodes.get_pg", return_value=type("Panel", (), calls)())

    async def test_nodes_in_trouble_come_first_and_connecting_is_recorded(self) -> None:
        nodes = [{"id": 1, "name": "A", "status": "connected"}, {"id": 2, "name": "B", "status": "error"}]
        reconnect = AsyncMock()
        with self._panel(get_nodes=AsyncMock(return_value=nodes), reconnect_node=reconnect):
            page = (await self.get("nodes")).json()
            self.assertEqual(([n["id"] for n in page["items"]], page["down"]), ([2, 1], 1))
            self.assertEqual(page["items"][0]["state"], "خطا")
            self.assertTrue(await self.ok("nodes/2/reconnect"))
        reconnect.assert_awaited_once_with(2)
        self.assertEqual(await self.actions(), [("node_reconnect", None, 2)])

    async def test_a_silent_panel_gives_a_safe_message(self) -> None:
        with self._panel(get_nodes=AsyncMock(side_effect=httpx.ConnectError("10.0.0.1 secret"))):
            answer = await self.get("nodes")
        self.assertGreaterEqual(answer.status_code, 400)
        self.assertNotIn("secret", answer.text)


class ResellerTests(StaffStoreCase):
    async def test_the_admin_sees_the_shops_with_their_figures(self) -> None:
        self.caller = ADMIN
        page = (await self.get("resellers?sort=s")).json()
        self.assertEqual((page["items"][0]["id"], page["items"][0]["sales"], page["total"]), (OWNER, 100_000, 3))
        self.assertNotIn("نماینده", [tag["text"] for item in page["items"] for tag in item["tags"]])
        card = (await self.get(f"resellers/{OWNER}")).json()
        self.assertEqual((card["customers"], card["sales"], card["state"], card["has_package"]), (1, 100_000, "", False))
        self.assertEqual((await self.get(f"resellers/{CUSTOMER}")).status_code, 404, "a customer is not a reseller")

    async def test_a_stopped_shop_is_marked(self) -> None:
        await self.session.execute(update(ResellerProfile).where(ResellerProfile.user_id == OWNER).values(is_active=False))
        await self.session.commit()
        self.caller = ADMIN
        self.assertEqual((await self.get(f"resellers/{OWNER}")).json()["state"], "غیرفعال")
        row = next(item for item in (await self.get("resellers")).json()["items"] if item["id"] == OWNER)
        self.assertEqual((row["tags"][0]["text"], row["tags"][0]["tone"]), ("غیرفعال", "danger"))

    async def test_a_shop_is_found_by_its_owner(self) -> None:
        self.caller = ADMIN
        number = await self.session.scalar(select(BotUser.telegram_id).where(BotUser.id == OWNER))
        found = (await self.get(f"resellers?q={number}")).json()
        self.assertEqual(([item["id"] for item in found["items"]], found["total"], found["items"][0]["sub"]), ([OWNER], 1, str(number)))
        self.assertEqual((await self.get("resellers?q=nobody")).json()["total"], 0)
        self.assertEqual((await self.get("resellers?q=%25")).json()["total"], 0, "a wildcard is a letter, not every shop")


class ShortcutTests(StaffStoreCase):
    async def test_a_choice_is_kept_for_its_owner_and_never_goes_beyond_their_rights(self) -> None:
        self.assertEqual([s["id"] for s in (await self.get("shortcuts")).json()["chosen"]][:1], ["receipts"])
        self.assertTrue(await self.ok("shortcuts", keys=["plan", "gift_code"]))
        self.assertEqual([s["id"] for s in (await self.get("shortcuts")).json()["chosen"]], ["plan", "gift_code"])
        self.assertEqual((await self.post("shortcuts", keys=["backup"])).status_code, 400)
        self.caller = OTHER_OWNER
        self.assertNotIn("plan", [s["id"] for s in (await self.get("shortcuts")).json()["chosen"]])

    async def offered(self) -> dict[str, dict]:
        found = (await self.get("shortcuts")).json()
        return {item["id"]: item for item in (*found["chosen"], *found["others"])}

    async def test_the_first_choice_holds_only_what_the_person_may_open(self) -> None:
        self.caller = ADMIN
        self.assertEqual((await self.get("shortcuts")).json()["default_keys"], ["receipts", "tickets", "user", "reports"])
        self.caller = OTHER_OWNER
        found = (await self.get("shortcuts")).json()
        offered = {item["id"] for item in (*found["chosen"], *found["others"])}
        self.assertLess(set(found["default_keys"]), {"receipts", "tickets", "user", "reports"})
        self.assertLessEqual(set(found["default_keys"]), offered)

    async def test_every_shortcut_says_its_own_place_whether_it_is_on_or_off(self) -> None:
        before = {key: item["place"] for key, item in (await self.offered()).items()}
        self.assertEqual(sorted(before.values()), list(range(len(before))))
        answer = await self.client.post("/api/mini/staff/shortcuts", json={"keys": [max(before, key=before.get)]})
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual({key: item["place"] for key, item in (await self.offered()).items()}, before)

    async def test_the_owner_is_offered_the_pages_of_the_vpn_panel(self) -> None:
        self.assertNotIn("pg_overview", await self.offered())
        self.caller = ADMIN
        offered = await self.offered()
        self.assertEqual({key: offered[key]["path"] for key in ("pg_overview", "pg_users")}, {"pg_overview": "/pg", "pg_users": "/pg/users"})

    async def test_a_representative_is_offered_their_children_and_the_page_of_their_package(self) -> None:
        self.assertNotIn("resellers", await self.offered())
        rights = {"can_create_children": True, "has_children": True}
        with patch("app.services.miniapp_shortcuts.attach_family_rights", AsyncMock(side_effect=lambda _s, record: {**record, **rights})):
            offered = await self.offered()
        self.assertEqual((offered["resellers"]["label"], offered["resellers"]["path"]), ("زیرمجموعه‌ها", ""))
        # A shop's own Mini App has no screen for the package, so the tile opens the web panel.
        self.assertEqual(offered["my_subscription"]["path"], "/my-subscription")

    async def test_the_choice_of_the_panels_home_is_another_one(self) -> None:
        self.assertTrue(await self.ok("shortcuts", keys=["plan"]))
        owner = await self.session.get(BotUser, OWNER)
        staff = await desk_staff(self.session, await mini_staff(self.session, owner, PLATFORM_SCOPE))
        chosen = (await load_home_shortcuts(self.session, staff)).chosen
        self.assertNotEqual([shortcut.key for shortcut in chosen], ["plan"])


if __name__ == "__main__":
    unittest.main()
