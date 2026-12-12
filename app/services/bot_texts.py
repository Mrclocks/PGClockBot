"""Catalog of fixed bot texts that the platform and each shop can reword.

Every text is a setting whose default is the wording the bot always used, so nothing changes
until someone edits it. Texts are grouped by the message they appear in; one group is what the
in-menu editor lists under that message, and what the bot and web settings show as one card.
Values may carry premium (custom) emoji; ``bot_text_render`` turns them into HTML, rich text or
a button. This module holds definitions only, so ``rich_text`` and ``users`` can import it.
"""

from __future__ import annotations

from dataclasses import dataclass

LINE = "line"
BUTTON = "button"
LINE_MAX_LENGTH = 200
BUTTON_MAX_LENGTH = 64


@dataclass(frozen=True, slots=True)
class BotText:
    """One editable text: its setting key, its name in the editors and the built-in wording."""

    key: str
    label: str
    default: str
    kind: str = LINE
    placeholders: tuple[str, ...] = ()

    @property
    def max_length(self) -> int:
        return BUTTON_MAX_LENGTH if self.kind == BUTTON else LINE_MAX_LENGTH


@dataclass(frozen=True, slots=True)
class BotTextGroup:
    """The texts of one message; ``id`` is short because it travels in callback data."""

    id: str
    title: str
    texts: tuple[BotText, ...]


ORDER_ID = "order_id"
# The service's name as the customer knows it (service_preferences.service_label).
SERVICE_NAME_VAR = "service_name"

INVOICE = BotTextGroup(
    "inv",
    "فاکتور خرید",
    (
        BotText("checkout_title", "عنوان فاکتور", "🧾 سفارش #{order_id}", placeholders=(ORDER_ID,)),
        BotText("checkout_title_bulk", "عنوان فاکتور عمده", "🧾 سفارش عمده #{order_id}", placeholders=(ORDER_ID,)),
        BotText("checkout_label_plan", "برچسب پلن", "💎 پلن"),
        BotText("checkout_label_duration", "برچسب مدت", "⏱ مدت"),
        BotText("checkout_label_volume", "برچسب حجم", "📦 حجم"),
        BotText("checkout_label_quantity", "برچسب تعداد", "🔢 تعداد"),
        BotText("checkout_label_price", "برچسب قیمت", "🏷 قیمت"),
        BotText("checkout_label_service_name", "برچسب نام سرویس", "✏️ نام سرویس"),
        BotText("checkout_label_discount", "برچسب تخفیف", "🏷 تخفیف"),
        BotText("checkout_label_auto_discount", "برچسب تخفیف خودکار", "🏷 تخفیف خودکار"),
        BotText("checkout_label_random_discount", "برچسب تخفیف تصادفی", "🏷 تخفیف تصادفی"),
        BotText("checkout_label_amount", "برچسب مبلغ قابل پرداخت", "💰 مبلغ قابل پرداخت"),
        BotText("checkout_label_cashback", "برچسب کش‌بک", "🎁 کش‌بک این خرید"),
    ),
)

WALLET = BotTextGroup(
    "wal",
    "کیف پول",
    (
        BotText("wallet_label_balance", "برچسب موجودی", "💵 موجودی"),
        BotText("wallet_label_points", "برچسب امتیاز", "⭐ امتیاز"),
    ),
)

SERVICE_NAME = BotTextGroup(
    "snm",
    "مرحلهٔ نام سرویس",
    (
        BotText("service_name_title", "عنوان", "✏️ نام سرویس"),
        BotText(
            "service_name_prompt",
            "راهنما",
            "نامی که می‌خواهید روی سرویس باشد را بفرستید، یا «اسم تصادفی» را بزنید.",
        ),
        BotText("service_name_btn_random", "دکمهٔ اسم تصادفی", "🎲 اسم تصادفی", kind=BUTTON),
        BotText("service_name_btn_cancel", "دکمهٔ انصراف", "❌ انصراف", kind=BUTTON),
    ),
)

SERVICE_CARD = BotTextGroup(
    "svc",
    "کارت سرویس",
    (
        BotText("service_card_title", "عنوان کارت", "📦 سرویس شما"),
        BotText("service_card_label_used", "برچسب مصرف‌شده", "مصرف‌شده"),
        BotText("service_card_label_left", "برچسب باقی‌مانده", "باقی‌مانده"),
        BotText("service_card_label_total", "برچسب حجم کل", "حجم کل"),
        BotText("service_card_label_volume", "برچسب حجم (بدون اطلاعات مصرف)", "حجم"),
        BotText("service_card_label_expiry", "برچسب انقضا", "انقضا"),
        BotText("service_card_label_time_left", "برچسب زمان مانده", "زمان مانده"),
        BotText("service_card_details", "عنوان جزئیات بیشتر", "جزئیات بیشتر"),
        BotText("service_card_label_last_online", "برچسب آخرین آنلاین", "⏱ آخرین آنلاین"),
    ),
)

FIRST_CONNECT = BotTextGroup(
    "fcn",
    "اولین اتصال",
    (
        BotText(
            "first_connect_notice",
            "پیام اولین اتصال",
            "سرویس {service_name} برای اولین بار وصل شد. از اینترنت آزاد لذت ببرید.",
            placeholders=(SERVICE_NAME_VAR,),
        ),
        BotText("first_connect_btn_view", "دکمهٔ مشاهدهٔ سرویس", "مشاهده سرویس", kind=BUTTON),
    ),
)

GROUPS: tuple[BotTextGroup, ...] = (INVOICE, WALLET, SERVICE_NAME, SERVICE_CARD, FIRST_CONNECT)
GROUPS_BY_ID: dict[str, BotTextGroup] = {group.id: group for group in GROUPS}
TEXTS: dict[str, BotText] = {text.key: text for group in GROUPS for text in group.texts}
BOT_TEXT_DEFAULTS: dict[str, str] = {key: text.default for key, text in TEXTS.items()}
BOT_TEXT_KEYS: frozenset[str] = frozenset(TEXTS)
# Texts that take placeholders, with the names each one may use.
BOT_TEXT_PLACEHOLDERS: dict[str, frozenset[str]] = {
    key: frozenset(text.placeholders) for key, text in TEXTS.items() if text.placeholders
}

# Menus of the in-menu editor whose panel also lists one group of texts.
SCREEN_TEXT_GROUPS: dict[str, str] = {"c.wallet": WALLET.id, "c.service": SERVICE_CARD.id}

_HELP = "خالی = متن پیش‌فرض. ایموجی پریمیوم را از ربات بفرستید (حالت ویرایش منوها یا تنظیمات ربات)."
WEB_GROUP_PREFIX = "متن‌های "
# Bot settings screens list at most this many fields.
BOT_FIELDS_PER_SCREEN = 8


def web_group_name(group: BotTextGroup) -> str:
    return f"{WEB_GROUP_PREFIX}{group.title}"


def web_setting_groups() -> dict[str, list[tuple[str, str, str, str]]]:
    """One web settings card per message, every text a one-line field."""
    groups: dict[str, list[tuple[str, str, str, str]]] = {}
    for group in GROUPS:
        fields = []
        for text in group.texts:
            names = " ".join(f"{{{name}}}" for name in text.placeholders)
            help_text = f"متغیرها: {names}. {_HELP}" if names else _HELP
            fields.append((text.key, text.label, "text", help_text))
        groups[web_group_name(group)] = fields
    return groups


def bot_setting_subs() -> list[tuple[str, str, list[tuple[str, str, str]]]]:
    """Bot settings screens: (sub id, title, fields), a long group split into short screens."""
    subs: list[tuple[str, str, list[tuple[str, str, str]]]] = []
    for group in GROUPS:
        fields = [(text.key, text.label, "text") for text in group.texts]
        chunks = [fields[i : i + BOT_FIELDS_PER_SCREEN] for i in range(0, len(fields), BOT_FIELDS_PER_SCREEN)]
        for number, chunk in enumerate(chunks, start=1):
            title = group.title if len(chunks) == 1 else f"{group.title} ({number})"
            subs.append((f"bt_{group.id}{number}", title, chunk))
    return subs
