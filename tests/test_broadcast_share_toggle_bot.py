"""«قابل فوروارد» on the bot's group-message confirm card, owner and shop: off by default, shown only with buttons,
and the queued broadcast keeps the choice."""

from __future__ import annotations

from sqlalchemy import select

from app.bot.broadcast_segments import PLATFORM_PICK, SHOP_PICK
from app.bot.share_toggle import SHARE_OFF, SHARE_ON
from app.db.models import BotUser, BroadcastLog
# A module import, so pytest does not collect the reused flow classes a second time here.
from tests import test_broadcast_segments_bot as segments


class ShareToggleMixin:
    pick: str
    send_label: str

    def buttons(self) -> list[str]:
        return [text for m in self.sim.telegram.visible() for text in m.buttons()]

    async def compose(self, *, with_buttons: bool) -> None:
        await self.show("x", f"{self.pick}all")
        await self.sim.tap("x")
        await self.sim.type("سلام")
        if with_buttons:
            await self.sim.tap("بله، دکمه بگذار")
            await self.sim.tap("پشتیبانی")
            await self.sim.tap("ادامه (1)")
            await self.sim.tap("✅ ارسال")
        else:
            await self.sim.tap("ارسال بدون دکمه")

    async def queued(self) -> BroadcastLog:
        async with self.sim.Session() as session:
            return await session.scalar(select(BroadcastLog))

    async def test_turning_it_on_queues_a_shareable_broadcast(self) -> None:
        await self.compose(with_buttons=True)
        self.assertIn(SHARE_OFF, self.buttons())
        await self.sim.tap(SHARE_OFF)
        self.assertIn(SHARE_ON, self.buttons())
        # The preview now shows the buttons as recipients will get them: links that open the bot.
        targets = [data for m in self.sim.telegram.visible() for row in m.inline for _t, data in row]
        self.assertTrue(any(d.startswith("https://t.me/") and "start=go_support" in d for d in targets), targets)
        await self.sim.tap(self.send_label)
        log = await self.queued()
        self.assertIsNotNone(log)
        self.assertTrue(log.share_buttons)

    async def test_it_is_off_by_default(self) -> None:
        await self.compose(with_buttons=True)
        await self.sim.tap(self.send_label)
        self.assertFalse((await self.queued()).share_buttons)

    async def test_a_message_without_buttons_has_no_switch(self) -> None:
        await self.compose(with_buttons=False)
        self.assertNotIn(SHARE_OFF, self.buttons())


class OwnerShareToggleTests(ShareToggleMixin, segments.OwnerFlowTests):
    pick = PLATFORM_PICK
    send_label = "ارسال برای"

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.sim.Session() as session:
            session.add(BotUser(id=2, telegram_id=6000, referral_code="c2", role="user"))
            await session.commit()


class ShopShareToggleTests(ShareToggleMixin, segments.ShopFlowTests):
    pick = SHOP_PICK
    send_label = "تأیید و ارسال"

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.sim.Session() as session:
            session.add(BotUser(id=3, telegram_id=6001, referral_code="c3", role="user", reseller_id=self.sim.shop_owner_id))
            await session.commit()


# Only the fixtures of the segment flow tests are reused; their own tests run in their module.
for _base in (segments.OwnerFlowTests, segments.ShopFlowTests):
    for _name in [n for n in vars(_base) if n.startswith("test_")]:
        for _cls in (OwnerShareToggleTests, ShopShareToggleTests):
            setattr(_cls, _name, None)
del _base, _cls, _name
