"""Write a ``MigrationPlan`` into an empty install, in one transaction.

Everything or nothing: the last step compares what the database now holds with the plan, and any difference
rolls the whole import back. A marker row written in the same transaction makes a second import impossible.
Rows are inserted in bulk with their original dates, so no sale event, message or reward is triggered.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, TypeVar

from sqlalchemy import func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    BotUser,
    BotUserShop,
    ChargeCode,
    ChargeCodeUse,
    OldServiceLink,
    Order,
    OrderStatus,
    Payment,
    PaymentMethod,
    PaymentStatus,
    Plan,
    PlanCategory,
    PurchaseContact,
    ResellerApplication,
    ResellerApplicationStatus,
    ResellerPlan,
    Role,
    Setting,
    ShopCreditAccount,
    ShopWallet,
    TrialClaim,
    UserService,
    WalletTransaction,
)
from app.services.bot_migration.code_rules import CodeRefused, code_row
from app.services.bot_migration.note_prefixes import (
    ADDON_NOTE_PREFIX,
    PURCHASE_NOTE_PREFIX,
    RENEWAL_NOTE_PREFIX,
    UNPRICED_NOTE_PREFIX,
)
from app.services.bot_migration.planning import MigrationPlan, Shop
from app.services.bot_migration.source_data import Issue, SourcePlan, SourceRepresentative, SourceService, toman
from app.services.bot_user_admin import sync_service_quota_cache
from app.services.color_tags import DEFAULT_COLOR_TAG
from app.services.date_display import format_date
from app.services.device_limit import HwidPolicy, is_valid_device_count
from app.services.numbers import to_fa_digits
from app.services.old_service_links import OLD_LINK_DOMAIN_KEY
from app.services.pasarguard import extract_sub_token, user_subscription_url
from app.services.payment_destinations import KEY_CARDS, MAX_ITEMS, dump_payment_cards, parse_payment_cards, validate_card_number
from app.services.resellers import DEFAULT_FEATURE_PERMS
from app.services.secret_box import seal_bot_token
from app.services.trial_contact import hash_trial_phone
from app.services.wallet import OpeningBalance, set_opening_balances

DONE_KEY = "bot_migration_done"
HANDOVER_KEY = "bot_migration_handover"
BOTS_KEY = "bot_migration_bots"  # user id -> sealed token of the bot to connect after approval
APPROVE_KEY = "bot_migration_approve"  # applications to approve without asking again
REMARK = "migrated"
OPENING_REASON = "انتقال موجودی از ربات قبلی"
MOVED_PLAN_NAME = "منتقل‌شده از ربات قبلی"
_MOVED_PLAN_NOTE = "پلن سرویس‌هایی که پلنشان در ربات قبلی معلوم نبود. فروشی نیست؛ آن را فعال نکنید."
REPRESENTATIVE_PLAN_NAME = "نمایندگان منتقل‌شده"
_NOTE_PREFIX = {
    "purchase": PURCHASE_NOTE_PREFIX, "renewal": RENEWAL_NOTE_PREFIX, "addon": ADDON_NOTE_PREFIX,
    "unpriced": UNPRICED_NOTE_PREFIX,
}
_CHUNK = 1000
_LOCK_KEY = 0x50474D49  # advisory lock: two imports never run together

Progress = Callable[[str], None]
T = TypeVar("T")


class MigrationRefused(ValueError):
    """The import cannot run here or did not add up; nothing was written. The message is safe to show."""


@dataclass(slots=True)
class MigrationResult:
    source: str
    users: int = 0
    services: int = 0
    balance_total: int = 0
    representatives: int = 0
    plans: int = 0
    orders: int = 0
    topups: int = 0
    codes: int = 0
    cards: int = 0
    issues: list[Issue] = field(default_factory=list)

    def counts(self) -> dict[str, Any]:
        return {
            "source": self.source, "users": self.users, "services": self.services, "balance_total": self.balance_total,
            "representatives": self.representatives, "plans": self.plans, "orders": self.orders,
            "topups": self.topups, "codes": self.codes, "cards": self.cards,
        }


def _chunks(rows: Sequence[T]) -> Iterator[Sequence[T]]:
    for start in range(0, len(rows), _CHUNK):
        yield rows[start : start + _CHUNK]


async def _insert(session: AsyncSession, model: type, rows: Sequence[dict[str, Any]]) -> None:
    for chunk in _chunks(rows):
        await session.execute(insert(model), list(chunk))


async def _insert_missing(session: AsyncSession, model: type, rows: Sequence[dict[str, Any]]) -> None:
    """For rows an account that signed up before the import (an administrator) may already have."""
    for chunk in _chunks(rows):
        await session.execute(pg_insert(model).values(list(chunk)).on_conflict_do_nothing())


async def _insert_ids(session: AsyncSession, model: Any, rows: Sequence[dict[str, Any]]) -> list[int]:
    """The new ids, in the order of ``rows``."""
    ids: list[int] = []
    for chunk in _chunks(rows):
        statement = insert(model).returning(model.id, sort_by_parameter_order=True)
        ids.extend(int(value) for value in (await session.scalars(statement, list(chunk))).all())
    return ids


async def migration_done(session: AsyncSession) -> dict[str, Any] | None:
    """What an earlier import brought in; None when there was none."""
    raw = await session.scalar(select(Setting.value).where(Setting.key == DONE_KEY))
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


async def assert_empty_install(session: AsyncSession) -> None:
    """Refuse an install that already serves customers: an import never merges two histories."""
    if await migration_done(session) is not None:
        raise MigrationRefused("مهاجرت قبلاً یک بار روی این نصب انجام شده است.")
    customers = await session.scalar(select(BotUser.id).where(BotUser.role != Role.ADMIN.value).limit(1))
    in_use = customers or await session.scalar(select(UserService.id).limit(1)) or await session.scalar(select(Order.id).limit(1))
    if in_use:
        raise MigrationRefused("این نصب کاربر یا سفارش دارد؛ مهاجرت فقط روی نصب تازه انجام می‌شود.")


class _Writer:
    def __init__(self, session: AsyncSession, plan: MigrationPlan, *, phone_secret: str) -> None:
        self.session, self.plan, self.phone_secret = session, plan, phone_secret
        self.now = datetime.now(timezone.utc)
        self.user_ids: dict[int, int] = {}
        self.outsiders = 0  # administrators who signed up here and are not in the old bot
        self.plan_ids: list[int] = []  # in the order of ``plan.plans``
        self.moved_plan_id: int | None = None
        self.service_ids: dict[str, int] = {}
        self.result = MigrationResult(source=plan.data.kind, issues=list(plan.issues))

    def shop_id(self, shop: Shop) -> int | None:
        return self.user_ids[shop] if shop is not None else None

    async def users(self) -> None:
        source = self.plan.users
        existing = (await self.session.execute(select(BotUser.telegram_id, BotUser.id).limit(_CHUNK))).all()
        self.user_ids = {int(tid): int(uid) for tid, uid in existing if int(tid) in source}
        self.outsiders = int(await self.session.scalar(
            select(func.count(func.distinct(BotUserShop.bot_user_id)))
            .where(BotUserShop.bot_user_id.not_in(list(self.user_ids.values())))
        ) or 0)
        new = [user for tid, user in source.items() if tid not in self.user_ids]
        ids = await _insert_ids(self.session, BotUser, [
            {
                "telegram_id": user.telegram_id, "username": user.username, "role": Role.USER.value,
                # The old bot's invite links carry the Telegram id, so they keep working.
                "referral_code": str(user.telegram_id), "color_tag": DEFAULT_COLOR_TAG,
                "is_blocked": user.is_blocked, "staff_note": user.block_reason,
                "created_at": user.joined_at or self.now, "join_notified_at": self.now,
            }
            for user in new
        ])
        for chunk in _chunks([{"id": uid, "referral_code": str(tid)} for tid, uid in self.user_ids.items()]):
            # An administrator signed up here first; the invite links they shared from the old bot must work too.
            await self.session.execute(update(BotUser), list(chunk))
        self.user_ids.update(zip((user.telegram_id for user in new), ids, strict=True))
        self.result.users = len(source)
        await self._attribution()

    async def _attribution(self) -> None:
        rows, members = [], []
        for tid, user in self.plan.users.items():
            uid, home = self.user_ids[tid], self.plan.home_shop[tid]
            referrer = user.referrer_id if user.referrer_id != tid else None
            referrer_uid = self.user_ids.get(referrer) if referrer is not None else None
            if referrer_uid is not None or home is not None:
                rows.append({
                    "id": uid, "referred_by_id": referrer_uid, "reseller_id": self.shop_id(home),
                    "referral_shop_id": self.shop_id(home) if referrer_uid is not None else None,
                })
            members.extend(
                {"bot_user_id": uid, "shop_id": self.shop_id(shop), "created_at": user.joined_at or self.now}
                for shop in self.plan.memberships[tid]
            )
        for chunk in _chunks(rows):
            await self.session.execute(update(BotUser), list(chunk))
        await _insert_missing(self.session, BotUserShop, members)

    async def contacts_and_trials(self) -> None:
        contacts, trials = [], []
        bad_phones = 0
        for tid, user in self.plan.users.items():
            uid, shop = self.user_ids[tid], self.shop_id(self.plan.home_shop[tid])
            if user.trial_used:
                trials.append({"user_id": uid, "telegram_id": tid, "shop_key": str(shop) if shop else "platform"})
            if not user.phone:
                continue
            try:
                hashed = hash_trial_phone(user.phone, secret=self.phone_secret, require_iran=False)
            except ValueError:
                bad_phones += 1
                continue
            contacts.append({"user_id": uid, "shop_key": shop or 0, "telegram_id": tid, "phone_hash": hashed})
        await _insert_missing(self.session, TrialClaim, trials)
        await _insert_missing(self.session, PurchaseContact, contacts)
        if bad_phones:
            self.result.issues.append(Issue(
                "bad_phone", str(bad_phones), "شمارهٔ موبایل خوانده نشد؛ کاربر بدون شماره منتقل شد", bad_phones))

    async def balances(self) -> None:
        rows = [
            OpeningBalance(self.user_ids[tid], self.shop_id(shop), amount)
            for (tid, shop), amount in self.plan.balances.items()
        ]
        await set_opening_balances(self.session, rows, OPENING_REASON)
        self.result.balance_total = sum(row.amount for row in rows)

    async def plans(self) -> None:
        names = list(dict.fromkeys(p.source.categories[0] for p in self.plan.plans if p.source.categories))
        ids = await _insert_ids(self.session, PlanCategory, [
            {"name": name, "audience": "users", "sort_order": index} for index, name in enumerate(names)
        ])
        categories = dict(zip(names, ids, strict=True))
        self.plan_ids = await _insert_ids(self.session, Plan, [
            {
                "name": p.source.name, "price": p.source.price, "duration_days": p.source.duration_days,
                "data_limit_gb": p.source.data_limit_gb, "pg_group_ids": ",".join(map(str, p.group_ids)) or None,
                "category_id": categories[p.source.categories[0]] if p.source.categories else None,
                "is_active": p.is_active, "sort_order": index, **_device_limit(p.source),
            }
            for index, p in enumerate(self.plan.plans)
        ])
        self.result.plans = len(self.plan_ids)
        if self._needs_moved_plan():
            [self.moved_plan_id] = await _insert_ids(self.session, Plan, [{
                "name": MOVED_PLAN_NAME, "description": _MOVED_PLAN_NOTE, "price": 0, "duration_days": 0,
                "is_active": False, "sort_order": len(self.plan_ids),
            }])

    def _needs_moved_plan(self) -> bool:
        refs = [order.service_ref for order in self.plan.orders]
        refs += [link.source.ref for link in self.plan.services if not link.source.is_trial]
        return any(self.plan.service_plans.get(ref or "") is None for ref in refs)

    def _plan_of_service(self, service: SourceService) -> int | None:
        return None if service.is_trial else self._plan_of(service.ref)

    def _plan_of(self, service_ref: str | None) -> int | None:
        position = self.plan.service_plans.get(service_ref or "")
        return self.plan_ids[position] if position is not None else self.moved_plan_id

    async def services(self) -> None:
        rows = []
        for link in self.plan.services:
            url = user_subscription_url(link.panel_user)
            shaped = UserService()
            sync_service_quota_cache(shaped, link.panel_user)
            rows.append({
                "bot_user_id": self.user_ids[link.source.owner_id], "shop_id": self.shop_id(link.shop),
                "plan_id": self._plan_of_service(link.source), "pg_user_id": int(link.panel_user["id"]),
                "pg_username": str(link.panel_user["username"])[:128], "subscription_url": url,
                "subscription_token": extract_sub_token(url), "remark": REMARK,
                "created_at": link.source.created_at or self.now,
                # The customer heard the welcome and the warnings from the old bot. A warning is armed again
                # by the regular sweep once the service is clearly above the shop's threshold.
                "first_connect_done_at": self.now, "first_use_checked_at": self.now,
                "notified_expire": True, "notified_traffic": True,
                "quota_expire_at": shaped.quota_expire_at, "quota_status": shaped.quota_status,
                "quota_data_limit_bytes": shaped.quota_data_limit_bytes, "quota_synced_at": shaped.quota_synced_at,
            })
        ids = await _insert_ids(self.session, UserService, rows)
        self.service_ids = {link.source.ref: sid for link, sid in zip(self.plan.services, ids, strict=True)}
        self.result.services = len(ids)
        await self._old_links(ids)

    async def _old_links(self, service_ids: list[int]) -> None:
        """Links on the old bot's own domain open the service here (``old_service_links``)."""
        owners: dict[str, set[int]] = {}
        for link, service_id in zip(self.plan.services, service_ids, strict=True):
            for token in link.link_ids:
                owners.setdefault(token, set()).add(service_id)
        # An id that stood for two services opens neither: the wrong one would be somebody else's service.
        rows = [{"token": token, "service_id": min(ids)} for token, ids in owners.items() if len(ids) == 1]
        await _insert(self.session, OldServiceLink, rows)
        if rows and self.plan.data.link_domain:
            self.session.add(Setting(key=OLD_LINK_DOMAIN_KEY, value=self.plan.data.link_domain))

    async def history(self) -> None:
        orders = [
            {
                "user_id": self.user_ids[order.owner_id], "reseller_id": self.shop_id(order.shop_owner_id),
                "plan_id": self._plan_of(order.service_ref), "amount": order.amount,
                "service_id": self.service_ids.get(order.service_ref or ""), "status": (OrderStatus.CANCELLED if order.is_refunded else OrderStatus.DELIVERED).value,
                "payment_method": PaymentMethod.WALLET.value, "note": f"{_NOTE_PREFIX[order.kind]}{order.ref}",
                "created_at": order.at or _OLD, "updated_at": order.at or _OLD, "delivered_at": None if order.is_refunded else order.at or _OLD,
                "staff_notified_at": self.now, "unpaid_reminded_at": self.now,
            }
            for order in self.plan.orders
        ]
        order_ids = await _insert_ids(self.session, Order, orders)
        base = {"status": PaymentStatus.APPROVED.value, "receipt_file_id": None}
        payments = [
            {
                **base, "order_id": order_id, "user_id": row["user_id"], "amount": row["amount"], "is_wallet_topup": False,
                "method": PaymentMethod.WALLET.value, "wallet_shop_id": row["reseller_id"],
                "created_at": row["created_at"], "review_note": None,
            }
            for row, order_id in zip(orders, order_ids, strict=True)
            # Money that went back, or that nobody knows, is no payment.
            if row["status"] == OrderStatus.DELIVERED.value and row["amount"] > 0
        ]
        payments += [
            {
                **base, "order_id": None, "user_id": self.user_ids[top.owner_id], "amount": top.amount,
                "is_wallet_topup": True, "method": top.method, "wallet_shop_id": self.shop_id(top.shop_owner_id),
                "created_at": top.at or _OLD, "review_note": f"migrated:{top.ref}",
            }
            for top in self.plan.topups
        ]
        await _insert(self.session, Payment, payments)
        self.result.orders, self.result.topups = len(orders), len(self.plan.topups)

    async def representatives(self) -> None:
        reps = self.plan.representatives
        prices = sorted({self.plan.price_of(rep) for rep in reps})
        ids = await _insert_ids(self.session, ResellerPlan, [_representative_plan(price, len(prices)) for price in prices])
        plan_ids = dict(zip(prices, ids, strict=True))
        application_ids = await _insert_ids(self.session, ResellerApplication, [
            {
                "user_id": self.user_ids[rep.telegram_id], "plan_id": plan_ids[self.plan.price_of(rep)],
                "status": ResellerApplicationStatus.AWAITING_APPROVAL.value, "note": _representative_note(rep),
            }
            for rep in reps
        ])
        await self._credit_lines()
        handover = {str(self.user_ids[tid]): ids for tid, ids in self.plan.handover.items()}
        if handover:
            self.session.add(Setting(key=HANDOVER_KEY, value=json.dumps(handover)))
        self._shops_to_connect(application_ids)
        self.result.representatives = len(reps)

    def _shops_to_connect(self, application_ids: list[int]) -> None:
        reps = self.plan.representatives
        tokens = {str(self.user_ids[rep.telegram_id]): seal_bot_token(rep.bot_token) for rep in reps if rep.bot_token}
        if not all(tokens.values()):
            raise MigrationRefused("رمزنگاری توکن ربات نماینده‌ها ممکن نشد؛ هیچ چیزی ذخیره نشد.")
        if tokens:
            self.session.add(Setting(key=BOTS_KEY, value=json.dumps(tokens)))
        approve = [aid for aid, rep in zip(application_ids, reps, strict=True) if not rep.hold_reason]
        if self.plan.approve_representatives and approve:
            self.session.add(Setting(key=APPROVE_KEY, value=json.dumps(approve)))

    async def _credit_lines(self) -> None:
        """A representative who may owe keeps that right; a debt above it is covered, so the shop is not stopped."""
        rows = []
        for tid, rep in self.plan.data.representatives.items():
            debt = max(0, -self.plan.balances.get((tid, None), 0))
            if limit := max(rep.credit_limit, debt):
                rows.append({"shop_id": self.user_ids[tid], "credit_limit": min(limit, _MAX_CREDIT)})
            if debt > rep.credit_limit:
                self.result.issues.append(Issue(
                    "rep_debt", str(tid), f"نماینده {toman(debt)} بدهی دارد؛ همین مقدار سقف اعتبارش شد، سقف را بازبینی کنید",
                ))
        await _insert(self.session, ShopCreditAccount, rows)

    async def codes(self) -> None:
        rows: dict[str, dict[str, Any]] = {}
        uses: list[list[tuple[int, datetime | None]]] = []
        for code in self.plan.data.codes:
            try:
                shaped = code_row(code, self.plan.plans, self.plan_ids, now=self.now)
                if shaped["code"] in rows:
                    raise CodeRefused("کد دیگری با همین متن بود")
            except CodeRefused as exc:
                self.result.issues.append(Issue("code_skipped", code.code, str(exc)))
                continue
            rows[shaped["code"]] = shaped
            uses.append(code.uses)
        ids = await _insert_ids(self.session, ChargeCode, list(rows.values()))
        # Whoever used a code up in the old bot must not get it again here.
        await _insert(self.session, ChargeCodeUse, [
            {"charge_code_id": code_id, "user_id": self.user_ids[tid], "status": "consumed", "created_at": at or _OLD}
            for code_id, used in zip(ids, uses, strict=True) for tid, at in used if tid in self.user_ids
        ])
        self.result.codes = len(rows)

    async def cards(self) -> None:
        source = [card for card in self.plan.data.cards if validate_card_number(card.number) is None]
        if invalid := len(self.plan.data.cards) - len(source):
            self.result.issues.append(Issue("cards_skipped", to_fa_digits(invalid), "شمارهٔ کارت معتبر نبود", invalid))
        if not source:
            return
        saved = await self.session.scalar(select(Setting).where(Setting.key == KEY_CARDS))
        cards = parse_payment_cards(saved.value if saved else None)
        # Off until the owner turns them on: money must never go to a card nobody looked at.
        cards += [{"number": card.number, "holder": card.holder, "enabled": False, "sort": 100 + i} for i, card in enumerate(source)]
        if len(cards) > MAX_ITEMS:
            over = len(cards) - MAX_ITEMS
            self.result.issues.append(Issue("cards_skipped", to_fa_digits(over), "کارت بیشتر از سقف این پنل بود", over))
        value = dump_payment_cards(cards)
        if saved is None:
            self.session.add(Setting(key=KEY_CARDS, value=value))
        else:
            saved.value = value
        self.result.cards = len(source)

    async def verify(self) -> None:
        """The database must hold exactly what the plan says; otherwise nothing of this import stays."""
        await self.session.flush()
        services = await self.session.scalar(select(func.count(UserService.id)))
        people = await self.session.scalar(
            select(func.count(BotUser.id)).where(BotUser.id.in_(select(BotUserShop.bot_user_id)))
        )
        people = int(people or 0) - self.outsiders
        if services != len(self.plan.services) or people != len(self.plan.users):
            raise MigrationRefused("تعداد کاربران یا سرویس‌ها با ربات قبلی یکی نشد؛ هیچ چیزی ذخیره نشد.")
        await self._verify_owners()
        await self._verify_wallets()
        await self._verify_history()

    async def _verify_owners(self) -> None:
        """Every panel user in the hands, and the shop, of the person who had it in the old bot."""
        rows = await self.session.execute(select(UserService.pg_user_id, UserService.bot_user_id, UserService.shop_id))
        expected = {
            (int(link.panel_user["id"]), self.user_ids[link.source.owner_id], self.shop_id(link.shop)) for link in self.plan.services
        }
        if {tuple(row) for row in rows.all()} != expected:
            raise MigrationRefused("صاحب یکی از سرویس‌ها با ربات قبلی یکی نشد؛ هیچ چیزی ذخیره نشد.")

    async def _verify_wallets(self) -> None:
        """Every purse on its own: two mistakes that cancel out in the total would still be two wrong customers."""
        main = await self.session.execute(select(BotUser.id, BotUser.wallet_balance).where(BotUser.wallet_balance != 0))
        shops = await self.session.execute(select(ShopWallet.user_id, ShopWallet.reseller_id, ShopWallet.balance))
        ledger = await self.session.execute(
            select(WalletTransaction.user_id, WalletTransaction.reseller_id, func.sum(WalletTransaction.amount))
            .group_by(WalletTransaction.user_id, WalletTransaction.reseller_id)
        )
        purses = {(uid, None): amount for uid, amount in main.all()}
        purses |= {(uid, shop): amount for uid, shop, amount in shops.all()}
        expected = {(self.user_ids[tid], self.shop_id(shop)): amount for (tid, shop), amount in self.plan.balances.items()}
        booked = {(uid, shop): int(amount) for uid, shop, amount in ledger.all()}
        if purses != expected or booked != expected:
            raise MigrationRefused("موجودی یکی از کیف پول‌ها با ربات قبلی یکی نشد؛ هیچ چیزی ذخیره نشد.")

    async def _verify_history(self) -> None:
        orders = (await self.session.execute(select(func.count(Order.id), func.coalesce(func.sum(Order.amount), 0)))).one()
        topups = (await self.session.execute(
            select(func.count(Payment.id), func.coalesce(func.sum(Payment.amount), 0)).where(Payment.is_wallet_topup.is_(True))
        )).one()
        for saved, rows in ((orders, self.plan.orders), (topups, self.plan.topups)):
            if tuple(map(int, saved)) != (len(rows), sum(row.amount for row in rows)):
                raise MigrationRefused("سابقهٔ خریدها یا شارژها با ربات قبلی یکی نشد؛ هیچ چیزی ذخیره نشد.")


_OLD = datetime(2015, 1, 1, tzinfo=timezone.utc)  # history rows whose date the old bot never kept
_MAX_CREDIT = 2**31 - 1


def _representative_plan(price: int, count: int) -> dict[str, Any]:
    """A pay-as-you-go package: what the shop sells is taken from its wallet, like in the old bot."""
    name = REPRESENTATIVE_PLAN_NAME if count == 1 else f"{REPRESENTATIVE_PLAN_NAME} ({to_fa_digits(f'{price:,}')})"
    return {
        "name": name, "price": 0, "billing_mode": "payg", "price_per_gb": price,
        # Charged when volume is sold. Users the shop already sold were paid for, and are never charged again.
        "payg_basis": "traffic", "payg_charge_upfront": True,
        "web_permissions": DEFAULT_FEATURE_PERMS, "bot_permissions": DEFAULT_FEATURE_PERMS,
        "create_pg_admin": True, "create_web_access": True, "is_active": True, "sort_order": 100,
    }


def _representative_note(rep: SourceRepresentative) -> str:
    parts = [f"منتقل‌شده از ربات قبلی · {rep.label}"]
    if rep.bot_username:
        parts.append(f"ربات @{rep.bot_username}")
    if rep.expires_at:
        parts.append(f"پایان نمایندگی {format_date(rep.expires_at)}")
    if rep.hold_reason:
        parts.append(rep.hold_reason)
    return " · ".join(parts)


def _device_limit(plan: SourcePlan) -> dict[str, Any]:
    """The plan's device limit; one this panel's rules refuse is left to PasarGuard."""
    if plan.device_limit > 0 and is_valid_device_count(plan.device_limit):
        return {"hwid_policy": HwidPolicy.LIMIT.value, "hwid_limit": plan.device_limit}
    return {"hwid_policy": HwidPolicy.PANEL.value, "hwid_limit": None}


async def write_plan(
    session: AsyncSession, plan: MigrationPlan, *, phone_secret: str, progress: Progress = lambda _step: None
) -> MigrationResult:
    """Import the plan and commit; on any problem roll back and raise."""
    if plan.blockers:
        raise MigrationRefused(plan.blockers[0])
    writer = _Writer(session, plan, phone_secret=phone_secret)
    steps = (
        ("users", (writer.users, writer.contacts_and_trials)), ("balances", (writer.balances,)),
        ("services", (writer.plans, writer.services)), ("history", (writer.history,)),
        ("representatives", (writer.representatives, writer.codes, writer.cards)), ("verify", (writer.verify,)),
    )
    try:
        await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK_KEY})
        await assert_empty_install(session)
        for name, parts in steps:
            progress(name)
            for part in parts:
                await part()
        done = {**writer.result.counts(), "at": writer.now.isoformat()}
        session.add(Setting(key=DONE_KEY, value=json.dumps(done, ensure_ascii=False)))
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise MigrationRefused("دیتابیس یکی از ردیف‌ها را نپذیرفت؛ هیچ چیزی ذخیره نشد.") from exc
    except BaseException:
        await session.rollback()
        raise
    return writer.result
