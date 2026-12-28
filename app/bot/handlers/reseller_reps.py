"""Shop bot forms of a representative: create a sub-representative, change its volume and user cap.

The representative is always the one behind the bot the update arrived on; a form carries no
parent or level. The password is made here and shown once with the login card.
"""

from __future__ import annotations

import html
import logging
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.form_wizard import (
    REQUEST_KEY,
    BotContext,
    Choice,
    Step,
    Wizard,
    register_wizard,
    start_wizard,
    whole_number,
)
from app.bot.nav_input import UNLIMITED_ANSWER, zero_answer
from app.bot.sub_representative_entries import PANEL_CALLBACK
from app.db.models import BotUser, ChildPackage
from app.services import representative_desk as desk
from app.services.child_packages import active_packages, own_package
from app.services.date_display import format_date
from app.services.delete_reason import delete_reason_too_short
from app.services.formatting import format_number, format_toman
from app.services.prepaid_shares import PrepaidOffer
from app.services.principal_child_provisioning import Level2ProvisionRequest, provision_level2_child
from app.services.principal_lifecycle import PrincipalLifecycleError
from app.services.representative_child_period import MAX_DAYS
from app.services.representative_groups import GroupsChanged
from app.services.representative_login import LINK_MINUTES, login_card, telegram_url
from app.services.representative_rights import NOT_IN_PACKAGE, staff_may_create_children, staff_may_manage_children
from app.services.representative_share_changes import MAX_GB, MAX_USERS, Room
from app.services.representative_shares import ShareError
from app.services.representative_unification import shop_owner_staff

logger = logging.getLogger(__name__)

USERNAME_MAX = 64
REASON_MAX = 300
PENDING = "⏳ پاسخ پاسارگارد نرسید؛ ساخت خودکار کامل می‌شود و تا آن زمان ورود کار نمی‌کند."
NO_GROUP_CHOICE = "گروه‌ها از پاسارگارد خوانده نشد؛ کمی بعد دوباره تلاش کنید"
ONE_GROUP = "نمایندهٔ بالادست فقط یک گروه دارد؛ گروه دیگری برای انتخاب نیست"
NO_PACKAGES = "اول در «پلن‌های زیرمجموعه» یک پلن بسازید؛ تمدید با پلن انجام می‌شود"
NO_PERMISSIONS = "نمایندهٔ بالادست دسترسی دیگری ندارد که بدهد"
EXPECTED_AMOUNT = "_expected_amount"
# What the forms found out when they opened, for the questions they leave out.
HAS_PACKAGES, HAS_PERIOD = "_has_packages", "_has_period"
PRICE_UNKNOWN = "هزینهٔ این حجم الان از پاسارگارد حساب نشد؛ «ثبت» را نزنید و کمی بعد دوباره تلاش کنید."
KEEP_SAFE = "این رمز فقط همین‌جا نشان داده می‌شود. پیام را برای خود زیرمجموعه بفرستید و بعد پاک کنید."


async def child_staff(session: AsyncSession, context: BotContext) -> dict[str, Any] | None:
    """The owner of this shop bot, as the staff its services check; None for anybody else."""
    return await shop_owner_staff(
        session, context.db_user, is_reseller_bot=context.is_reseller_bot, reseller_owner_id=context.reseller_owner_id
    )


async def _creator(session: AsyncSession, context: BotContext) -> dict[str, Any] | None:
    staff = await child_staff(session, context)
    return staff if staff_may_create_children(staff) else None


async def child_manager(session: AsyncSession, context: BotContext) -> dict[str, Any] | None:
    staff = await child_staff(session, context)
    return staff if staff_may_manage_children(staff) else None


def package_line(package: ChildPackage) -> str:
    """What a package gives, in one short line."""
    users = f" · {format_number(package.users)} کاربر" if package.users else ""
    days = f"{format_number(package.duration_days)} روز" if package.duration_days else "بدون پایان جدا"
    return f"{format_number(package.gb)} گیگ{users} · {days}"


async def telegram_text(session: AsyncSession, staff: Mapping[str, Any], principal_id: int) -> str:
    """A fresh link that makes whoever opens it the owner of this shop in Telegram."""
    return _link_text(await telegram_url(session, staff, principal_id))


def _link_text(url: str) -> str:
    return (
        f"🔗 لینک اتصال تلگرام (تا {format_number(LINK_MINUTES)} دقیقه):\n<code>{html.escape(url)}</code>\n\n"
        "فقط برای خود زیرمجموعه بفرستید؛ هر کسی آن را باز کند صاحب این نمایندگی در تلگرام می‌شود."
    )


async def login_text(session: AsyncSession, staff: Mapping[str, Any], principal_id: int, username: str, password: str) -> str:
    """The login card: addresses, name, password and, until Telegram is connected, the link for it."""
    card = await login_card(session, staff, principal_id, (username, password))
    lines = ["🔑 <b>اطلاعات ورود</b>", ""]
    lines += [f"وب‌پنل: {html.escape(card.web_url)}"] if card.web_url else []
    lines += [f"پاسارگارد: {html.escape(card.pg_url)}"] if card.pg_url else []
    lines += [f"نام کاربری: <code>{html.escape(username)}</code>", f"رمز: <code>{html.escape(password)}</code>", "", KEEP_SAFE]
    return "\n".join([*lines, "", _link_text(card.telegram_url)] if card.telegram_url else lines)


def _username(raw: str) -> str:
    name = raw.strip()
    if not 3 <= len(name) <= USERNAME_MAX or any(ch.isspace() for ch in name):
        raise ValueError("نام کاربری ۳ تا ۶۴ حرف انگلیسی و بدون فاصله است؛ دوباره بفرستید.")
    return name


async def _create(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    package_id = int(values.get("package") or 0) or None
    result = await provision_level2_child(session, staff, Level2ProvisionRequest(
        pg_username=str(values["username"]), idempotency_key=str(values[REQUEST_KEY]), package_id=package_id,
        gb=int(values.get("gb") or 0), users=int(values.get("users") or 0), group_ids=tuple(int(gid) for gid in values.get("groups") or ()),
        expected_amount=values.get(EXPECTED_AMOUNT),
    ))
    if not result.created:
        return "این زیرمجموعه قبلاً ساخته شده است. برای دیدن رمز، از کارت او «رمز تازه» را بزنید."
    card = await login_text(session, staff, int(result.principal.id), result.pg_username, result.password)
    return f"{PENDING}\n\n{card}" if result.pending else card


async def change_child_share(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    try:
        result = await desk.change_share(
            session, staff, int(values["principal_id"]), gb=int(values["gb"]), users=int(values["users"]),
            expected_amount=values.get(EXPECTED_AMOUNT), period_gb=values.get("period_gb"),
        )
    except PrincipalLifecycleError as exc:
        raise ValueError(exc.message) from exc
    return "حجم و تعداد کاربر ذخیره شد." + ("" if result.applied else " پاسارگارد هنوز تأیید نکرده و خودکار تکرار می‌شود.")


async def change_child_end(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    try:
        ends_at = await desk.change_end(session, staff, int(values["principal_id"]), int(values["days"]) or None)
    except PrincipalLifecycleError as exc:
        raise ValueError(exc.message) from exc
    if ends_at is None:
        return "ذخیره شد؛ تا پایان اشتراک نمایندهٔ بالادست کار می‌کند."
    return f"زمان ذخیره شد؛ پایان: {format_date(ends_at)}"


async def group_choices(session: AsyncSession, staff: Any, values: dict[str, Any]) -> list[Choice]:
    """The groups the parent can pass on; none when they cannot be read, and the question is left out."""
    try:
        if "principal_id" in values:
            access = await desk.groups_of(session, await desk.managed_family(session, staff, int(values["principal_id"])))
        else:
            access = await desk.groups_for_new(session, staff)
    except (ShareError, PrincipalLifecycleError):
        logger.info("groups for a sub-representative are unknown", exc_info=True)
        return []
    return [Choice(str(choice.id), choice.name, choice.chosen) for choice in access.choices]


async def change_child_groups(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    if not values.get("groups"):
        raise ValueError(NO_GROUP_CHOICE)
    try:
        done = await desk.change_groups(session, staff, int(values["principal_id"]), [int(gid) for gid in values["groups"]])
    except PrincipalLifecycleError as exc:
        raise ValueError(exc.message) from exc
    return html.escape(groups_saved_text(done))


async def permission_choices(session: AsyncSession, staff: Any, values: dict[str, Any]) -> list[Choice]:
    family = await desk.managed_family(session, staff, int(values["principal_id"]))
    access = await desk.permissions_of(session, family)
    return [Choice(perm.key, perm.label, perm.key in access.chosen) for perm in access.choices]


async def change_child_permissions(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    try:
        await desk.change_permissions(session, staff, int(values["principal_id"]), values.get("permissions") or [])
    except PrincipalLifecycleError as exc:
        raise ValueError(exc.message) from exc
    return "دسترسی‌ها ذخیره شد و از همین حالا در پنل و رباتش اعمال می‌شود."


def groups_saved_text(done: GroupsChanged) -> str:
    text = f"گروه‌های این زیرمجموعه: {done.names}. سرویس‌های قبلی مشتریانش در گروه خودشان می‌مانند."
    if done.broken_plans:
        text += (
            f" توجه: {format_number(done.broken_plans)} پلن فعال فروشگاهش به گروه دیگری وصل است و خرید تازه از آن "
            "تحویل نمی‌شود؛ باید گروه آن پلن‌ها را عوض کند."
        )
    return text


def room_line(room: Room) -> str:
    gb = f"{format_number(room.gb)} گیگ" if room.gb is not None else "حجم نامحدود"
    users = f"{format_number(room.users)} کاربر" if room.users is not None else "کاربر نامحدود"
    return f"حداکثر چیزی که الان می‌توانید بدهید: {gb} · {users}"


async def _offer(session: AsyncSession, staff: Any, values: Mapping[str, Any]) -> PrepaidOffer | None:
    """The price of volume below a PAYG representative; None when volume comes out of a package."""
    if "principal_id" not in values:
        return await desk.offer_for_new(session, staff)
    return await desk.offer_for(session, staff, await desk.managed_family(session, staff, int(values["principal_id"])))


def price_line(offer: PrepaidOffer) -> str:
    if not offer.price_per_gb:
        return "پلن این نمایندگی قیمت جدا برای هر گیگ ندارد؛ حجم زیرمجموعه را نمی‌شود بیشتر کرد."
    paid = f"تا {format_number(offer.paid_gb)} گیگ قبلاً حساب شده است. " if offer.paid_gb else ""
    return (
        f"{paid}قیمت هر گیگ {format_toman(offer.price_per_gb)} است و موجودی قابل خرج "
        f"{format_toman(max(0, offer.spendable))}؛ یعنی حداکثر {format_number(offer.affordable_gb)} گیگ تازه."
    )


async def price_summary(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    """The cost shown above «ثبت»; the same amount is sent back, so a changed price is refused."""
    values.pop(EXPECTED_AMOUNT, None)
    try:
        offer = await _offer(session, staff, values)
    except (ShareError, PrincipalLifecycleError):
        logger.info("price of a share is unknown", exc_info=True)
        return PRICE_UNKNOWN
    if offer is None:
        return ""
    if not offer.price_per_gb:
        return price_line(offer)
    package = await own_package(session, staff, int(values["package"])) if values.get("package") else None
    wanted_gb = int(package.gb) if package is not None else int(values["gb"])
    values[EXPECTED_AMOUNT] = offer.amount_for(wanted_gb)
    return paid_note(wanted_gb - offer.paid_gb, values[EXPECTED_AMOUNT])


def paid_note(added_gb: int, amount: int) -> str:
    if not amount:
        return "این تغییر هزینه‌ای ندارد."
    return (
        f"💳 {format_number(added_gb)} گیگ، {format_toman(amount)} با زدن «ثبت» همان لحظه از کیف پول نمایندهٔ خریدار کم "
        "می‌شود. این پول برگشت ندارد، حتی اگر حجم فروخته یا مصرف نشود."
    )


async def room_intro(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    """What can be given now; the form works without it, saving checks it again."""
    try:
        offer = await _offer(session, staff, values)
        price = f"\n{price_line(offer)}" if offer is not None else ""
        if "principal_id" not in values:
            return room_line(await desk.own_room(session, staff)) + price
        family = await desk.managed_family(session, staff, int(values["principal_id"]))
        room = room_line(await desk.room_for(session, family.parent_shop_id, except_child=family.child_admin))
        return room + price + _current_line(await desk.child_card(session, family))
    except (ShareError, PrincipalLifecycleError):
        logger.info("room for a sub-representative is unknown", exc_info=True)
        return ""


def _current_line(card: desk.ChildCard) -> str:
    if not card.period_gb:
        return ""
    return f"\nالان: {format_number(card.fixed_gb)} گیگ ثابت و {format_number(card.period_gb)} گیگ فقط برای این دوره"


async def asks_period(session: AsyncSession, staff: Any, values: dict[str, Any]) -> dict[str, Any]:
    """Volume for one period needs a package with periods: not below a PAYG representative."""
    try:
        card = await desk.child_card(session, await desk.managed_family(session, staff, int(values["principal_id"])))
    except (ShareError, PrincipalLifecycleError):
        return {HAS_PERIOD: False}  # Saving refuses it with the reason.
    return {HAS_PERIOD: card.in_family and not card.is_prepaid}


def share_steps(package: str) -> tuple[Step, Step]:
    """The volume and user questions; ``package`` names whose package the share comes from."""
    return (
        Step("gb", "حجم (گیگ)", f"حجم ثابت او چند گیگ باشد؟ این مقدار از {package} کم می‌شود، یا اگر نماینده پلن مصرفی دارد پولش از کیف پولش.",
             parse=whole_number("حجم", 1, MAX_GB)),
        Step("users", "سقف کاربر", f"حداکثر چند کاربر بسازد؟ اگر {package} سقف کاربر دارد، عدد بفرستید.",
             parse=whole_number("سقف کاربر", 0, MAX_USERS), quick=(UNLIMITED_ANSWER,)),
    )


PERIOD_STEP = Step(
    "period_gb", "حجم این دوره (گیگ)", "جدا از حجم ثابت، فقط برای این دوره چند گیگ داشته باشد؟ با تمدید اشتراک نماینده برمی‌گردد.",
    parse=whole_number("حجم این دوره", 0, MAX_GB), quick=(zero_answer("بدون حجم جدا"),), when=lambda values: bool(values.get(HAS_PERIOD)),
)
END_STEP = Step(
    "days", "زمان", "از امروز چند روز کار کند؟ با رسیدن پایان، فروشش بسته و سه روز بعد سرویس مشتریانش قطع می‌شود.",
    parse=whole_number("زمان", 0, MAX_DAYS), quick=(zero_answer("♾ بدون پایان جدا"),),
)
END_LABELS = {"days": lambda value: f"{format_number(value)} روز" if value else "بدون پایان جدا"}
GROUP_STEP = Step(
    "groups", "گروه‌ها", "این زیرمجموعه به کدام گروه‌ها دسترسی داشته باشد؟ روشن‌ها را انتخاب و «ادامه» را بزنید.",
    load_choices=group_choices, multi=True,
)
PERMISSION_STEP = Step(
    "permissions", "دسترسی‌ها", "به کدام بخش‌ها دسترسی داشته باشد؟ فقط دسترسی‌های نمایندهٔ بالادست اینجاست. روشن‌ها را انتخاب و «ادامه» را بزنید.",
    load_choices=permission_choices, multi=True,
)
_SHARE_STEPS = share_steps("پلن خود شما")
SHARE_LABELS = {"gb": format_number, "period_gb": format_number, "users": lambda value: format_number(value) if value else "نامحدود"}



async def _creation_start(session: AsyncSession, staff: Any, _values: dict[str, Any]) -> dict[str, Any]:
    return {HAS_PACKAGES: bool(await active_packages(session, staff))}


async def _creation_packages(session: AsyncSession, staff: Any, _values: dict[str, Any]) -> list[Choice]:
    listed = [Choice(str(p.id), f"{p.name} · {package_line(p)}") for p in await active_packages(session, staff)]
    return [*listed, Choice("", "✍️ حجم و گروه دلخواه")]


def _by_hand(step: Step) -> Step:
    return replace(step, when=lambda values: not values.get("package"))


CREATE_WIZARD = register_wizard(Wizard(
    key="kidnew",
    title="ساخت زیرمجموعه",
    intro="رمز خودکار ساخته می‌شود و در پایان همراه آدرس ورود نشان داده می‌شود.",
    steps=(
        Step("username", "نام کاربری", "نام کاربری را با حروف انگلیسی و عدد بفرستید؛ بعداً تغییر نمی‌کند.", parse=_username),
        Step("package", "پلن", "با کدام پلن ساخته شود؟", load_choices=_creation_packages,
             when=lambda values: bool(values.get(HAS_PACKAGES))),
        *(_by_hand(step) for step in (*_SHARE_STEPS, GROUP_STEP)),
    ),
    authorize=_creator, submit=_create, load_intro=room_intro, back=lambda _staff: PANEL_CALLBACK, labels=SHARE_LABELS,
    load_initial=_creation_start, load_summary=price_summary,
))

SHARE_WIZARD = register_wizard(Wizard(
    key="kidvol", title="حجم و کاربر زیرمجموعه", steps=(*_SHARE_STEPS, PERIOD_STEP),
    authorize=child_manager, submit=change_child_share, load_intro=room_intro, back=lambda _staff: PANEL_CALLBACK, labels=SHARE_LABELS,
    load_initial=asks_period, load_summary=price_summary,
))


GROUPS_WIZARD = register_wizard(Wizard(
    key="kidgrp", title="گروه‌های زیرمجموعه", steps=(GROUP_STEP,),
    authorize=child_manager, submit=change_child_groups, back=lambda _staff: PANEL_CALLBACK,
))


PERMISSIONS_WIZARD = register_wizard(Wizard(
    key="kidperm", title="دسترسی‌های زیرمجموعه", steps=(PERMISSION_STEP,),
    authorize=child_manager, submit=change_child_permissions, back=lambda _staff: PANEL_CALLBACK,
))

END_WIZARD = register_wizard(Wizard(
    key="kidend", title="زمان زیرمجموعه", steps=(END_STEP,),
    authorize=child_manager, submit=change_child_end, back=lambda _staff: PANEL_CALLBACK, labels=END_LABELS,
))


def _reason(raw: str) -> str:
    reason = raw.strip()
    if delete_reason_too_short(reason) or len(reason) > REASON_MAX:
        raise ValueError(f"علت حذف را در ۳ تا {format_number(REASON_MAX)} حرف بنویسید.")
    return reason


async def _remove(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    try:
        moved = await desk.remove_child(
            session, staff, int(values["principal_id"]), reason=str(values["reason"]), actor=str(staff.get("username") or ""),
        )
    except PrincipalLifecycleError as exc:
        raise ValueError(exc.message) from exc
    return "زیرمجموعه حذف شد." + (f" {moved}." if moved else "")


REMOVE_WIZARD = register_wizard(Wizard(
    key="kiddel", title="حذف زیرمجموعه", intro=desk.REMOVE_EFFECT,
    steps=(Step("reason", "علت حذف", "علت حذف را بنویسید؛ برای خود زیرمجموعه فرستاده می‌شود.", parse=_reason),),
    authorize=child_manager, submit=_remove, back=lambda _staff: PANEL_CALLBACK,
))


async def assert_form_opens(session: AsyncSession, staff: Mapping[str, Any], action: str, principal_id: int) -> None:
    """Refuse a foreign sub-representative before a form opens, and say why there is nothing to choose."""
    family = await desk.managed_family(session, staff, principal_id)
    if action == "groups" and len((await desk.groups_of(session, family)).choices) < 2:
        raise ValueError(ONE_GROUP)
    if action == "perms" and not (await desk.permissions_of(session, family)).choices:
        raise ValueError(NO_PERMISSIONS)
    if action == "renew":
        card = await desk.child_card(session, family)
        if not await desk.packages_for(session, family, card.package_id):
            raise ValueError(NO_PACKAGES)


async def start_add_representative(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext,
    *, is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    """Shop hub entry «افزودن زیرمجموعه»."""
    staff = await _creator(session, BotContext(db_user, is_reseller_bot, reseller_owner_id))
    if staff is None:
        await message.answer(NOT_IN_PACKAGE)
        return
    refusal = (await desk.own_creation_state(session, staff)).refusal
    if refusal is not None:
        await message.answer(refusal)
        return
    await start_wizard(message, state, session, wizard=CREATE_WIZARD, actor=staff)
