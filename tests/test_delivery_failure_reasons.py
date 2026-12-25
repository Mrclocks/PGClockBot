"""«تحویل ناموفق» says why each delivery failed in our own words; the raw error is only in the server log."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, DeliveryFailure, Order, Plan
from app.services.delivery_failure_reasons import (
    BOT_CLOSED,
    NAME_TAKEN,
    NOT_SAVED,
    UNKNOWN_REASON,
    failure_reason,
    loggable_error,
)
from app.services.link_errors import PASARGUARD_ERRORS, LinkFault
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

NOW = datetime(2026, 1, 10, 9, 30, tzinfo=timezone.utc)
CASES = {
    "Telegram server says - Forbidden: bot was blocked by the user": BOT_CLOSED,
    "(sqlalchemy.dialects.postgresql.asyncpg.IntegrityError) INSERT INTO services": NOT_SAVED,
    "PasarGuard 409: user already exists": NAME_TAKEN,
    "ReadTimeout: https://10.0.0.5:8000/api/user timed out": PASARGUARD_ERRORS[LinkFault.TIMEOUT],
    "[Errno -2] Name or service not known": PASARGUARD_ERRORS[LinkFault.ADDRESS],
    "401 unauthorized for admin": PASARGUARD_ERRORS[LinkFault.LOGIN],
    "502 Bad Gateway": PASARGUARD_ERRORS[LinkFault.SERVER],
    "Zx9 whatever": UNKNOWN_REASON,
    "": UNKNOWN_REASON,
}
NOTE = re.compile(r'<td class="li-more li-note[^"]*"[^>]*>(.*?)</td>', re.S)


class FailureReasonTests(RoutesHarness):
    def test_each_known_cause_has_its_own_sentence(self) -> None:
        for error, reason in CASES.items():
            with self.subTest(error=error):
                self.assertEqual(failure_reason(error), reason)

    def test_our_own_persian_text_is_kept_unless_something_was_pasted_into_it(self) -> None:
        own = "پلن این سفارش حذف شده است."
        self.assertEqual(failure_reason(own), own)
        self.assertNotIn("10.0.0.5", failure_reason("خطا از پنل: 10.0.0.5 refused"))

    def test_the_log_keeps_the_detail_without_the_address(self) -> None:
        line = loggable_error("ReadTimeout: https://10.0.0.5:8000/api/user timed out at 10.0.0.6:443")
        self.assertIn("ReadTimeout", line)
        self.assertNotRegex(line, r"10\.0\.0\.")

    async def test_the_page_shows_the_reason_on_every_width_and_never_the_raw_error(self) -> None:
        raw = list(CASES)[:4]
        async with async_sessionmaker(self.engine)() as session:
            session.add_all([BotUser(id=1, telegram_id=101, referral_code="u1"),
                             Plan(id=1, name="P", price=1000, data_limit_gb=5, duration_days=30)])
            await session.flush()
            for n, error in enumerate(raw, start=1):
                session.add(Order(id=n, user_id=1, plan_id=1, amount=1000, status="paid"))
                await session.flush()
                session.add(DeliveryFailure(order_id=n, error=error, last_attempt_at=NOW))
            session.add(Order(id=9, user_id=1, plan_id=1, amount=1000, status="paid"))  # stuck, no recorded error
            await session.commit()
        page = (await self.call(OWNER_SESSION, "GET", "/finance?tab=delivery")).text
        notes = [re.sub(r"<[^>]+>", "", note).strip() for note in NOTE.findall(page)]
        self.assertEqual(len(notes), len(raw) + 1)
        self.assertTrue(all(notes), "a row without a reason")
        for error in raw:
            self.assertIn(CASES[error], notes)
        for detail in ("10.0.0.5", "sqlalchemy", "IntegrityError", "ReadTimeout", "already exists", "Forbidden"):
            self.assertNotIn(detail, page)
        for action in ("ادامه تحویل", "ارسال مجدد پیام", "حذف از لیست"):
            self.assertIn(f"«{action}»", page)
