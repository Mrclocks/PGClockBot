"""Editable titles and captions at the top of the bot's main menus.

Each title is a one-line setting (``screen_title_<screen>``) and each caption, the
sentence under the title, a setting of its own (``screen_caption_<screen>``); their
defaults are the texts the menus always showed. A stored value is plain text, or text
packed with its Telegram entities when it carries premium (custom) emoji. Both are
rendered escaped, with premium emoji as ``<tg-emoji>``, so stored text can never
inject markup. Titles also never contain ``<``, ``>`` or ``&`` (validated on save).
"""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import MessageEntity

from app.services.rich_text import (
    SCREEN_TEXT_KEY_PREFIXES,
    custom_emoji_html,
    first_custom_emoji_id,
    icon_heading_html,
    pack_rich_text,
    unpack_rich_text,
)

TITLE_MAX_LENGTH = 64
CAPTION_MAX_LENGTH = 600
CAPTION_MAX_LINES = 8
# Stored caption that hides the caption (an empty value falls back to the default).
CAPTION_HIDDEN = "-"
_FORBIDDEN_CHARS = frozenset("<>&")

SCREEN_TITLE_DEFAULTS: dict[str, str] = {
    "c.wallet": "👛 کیف پول",
    "c.support": "🎧 پشتیبانی",
    "c.loyalty": "⭐ باشگاه مشتریان",
    "c.services": "📦 سرویس‌های شما",
    "a.home": "🛠 پنل ادمین",
    "a.marketing": "🎁 تخفیف و جوایز",
    "a.reports": "📊 گزارش‌ها",
    "a.pg": "🖥 پاسارگارد",
    "a.support": "🎧 پشتیبانی",
    "a.loyalty": "⭐ باشگاه مشتریان",
    "a.users": "👥 کاربران ربات",
    "a.resellers": "🤝 نمایندگان",
    "a.settings": "⚙️ تنظیمات سریع",
    "a.settings.bot": "🎨 ظاهر و متن‌ها",
    "a.settings.sale": "💳 فروش و پرداخت",
    "a.settings.customer": "👥 مشتری و سرویس",
    "a.settings.system": "🖥 سیستم و نمایندگان",
    "a.look": "🎨 ظاهر و دکمه‌ها",
    "a.backup": "💾 بکاپ و نگهداری",
    "a.broadcast": "📢 پیام گروهی",
    "a.broadcast.new": "✍️ پیام جدید",
    "a.plans": "📦 فروش و پلن‌ها",
    "a.plans.users": "👥 پلن‌های کاربران",
    "a.plans.resellers": "🤝 پلن‌های نمایندگان",
    "r.home": "🤝 پنل نماینده",
    "r.settings": "⚙️ تنظیمات سریع فروشگاه",
    "r.plans": "💎 پلن‌های فروش",
    "r.customers": "👥 مشتریان",
    "r.reps": "🤝 نمایندگان",
    "r.sales": "📦 فروش و پلن‌ها",
    "r.rewards": "🎁 تخفیف و جوایز",
    "r.reports": "📊 گزارش‌ها",
    "r.account": "💼 حساب من",
    "r.broadcast": "📢 پیام گروهی",
}

_PICK_SECTION = "یک بخش را از دکمه‌های زیر انتخاب کنید."
_PICK_OPTION = "یک گزینه را از دکمه‌های زیر انتخاب کنید."
_PLAN_LIST_CAPTION = "برای دیدن فهرست، «📋 مشاهده پلن‌ها» را بزنید. افزودن پلن و مدیریت کاتالوگ از دکمه‌های زیر است."
_WEB_ONLY_SETTINGS = "ظاهر، رنگ، گزارش روزانه → وب‌پنل."

# One caption per menu, wherever the menu is opened from. Menus whose caption differed between
# two entry points use the more complete wording.
SCREEN_CAPTION_DEFAULTS: dict[str, str] = {
    "c.wallet": _PICK_OPTION,
    "c.loyalty": "",
    "c.services": "یکی را انتخاب کنید:",
    "a.home": "یک بخش را انتخاب کنید.",
    "a.marketing": "کدهای تخفیف و هدیه، کش‌بک و باشگاه مشتریان.",
    "a.reports": "داشبورد، گزارش مالی، رفتار کاربران و کار کارکنان.",
    "a.pg": "همهٔ بخش‌های پاسارگارد از دکمه‌های زیر باز می‌شود.",
    "a.support": "تیکت‌های کاربران و گزارش‌های قطعی.",
    "a.loyalty": _PICK_SECTION,
    "a.users": _PICK_OPTION,
    "a.resellers": _PICK_SECTION,
    "a.settings": _PICK_SECTION,
    "a.settings.bot": "دکمه‌ها، رنگ‌ها و متن‌هایی که مشتری می‌بیند.",
    "a.settings.sale": "فروشگاه، روش‌های پرداخت، خرید، تست و باشگاه.",
    "a.settings.customer": "کارهایی که مشتری با سرویسش می‌کند، ورود و پشتیبانی.",
    "a.settings.system": "نمایندگان، پاسارگارد، بکاپ و لینک‌ها.",
    "a.look": (
        "«✏️ حالت ویرایش منوها» هر منو را روی خودش عوض می‌کند: متن، رنگ، ترتیب، چیدمان و دکمه‌های نمایش‌داده‌شده.\n"
        "همین تغییرها به شکل فهرست هم زیر آن آمده‌اند."
    ),
    "a.backup": (
        "بکاپ کامل شامل دیتابیس همه فروشگاه‌ها، فایل‌های آپلودشده و حساب ورود وب‌پنل است.\n"
        "بکاپ پیش‌فرض بدون .env ساخته می‌شود (این فایل توکن‌ها و رمزها را دارد)؛ مثل بکاپ زمان‌بندی‌شده.\n"
        "بکاپ همراه .env فقط پس از تأیید امنیتی جداگانه ساخته می‌شود.\n"
        "پیش از هر ریستور، یک بکاپ ایمنی کامل (همراه .env) خودکار ساخته می‌شود."
    ),
    "a.broadcast": "پیام تازه بفرستید، یا کمپین‌ها، ارسال‌های قبلی و کانال‌ها را ببینید.",
    "a.broadcast.new": "مخاطبان پیام را انتخاب کنید:",
    "a.plans": "پلن‌ها و کاتالوگ، سفارش‌ها و رسیدهای پرداخت.",
    "a.plans.users": _PLAN_LIST_CAPTION,
    "a.plans.resellers": _PLAN_LIST_CAPTION,
    "r.home": "یک بخش را انتخاب کنید.",
    "r.settings": (
        "بخش را از دکمه‌های زیر انتخاب کنید.\n"
        f"فقط محدودهٔ همین فروشگاه — بدون تنظیمات پلتفرم.\n{_WEB_ONLY_SETTINGS}"
    ),
    "r.plans": "پلن تازه بسازید، یا برچسب دسته و بسته‌های حجم/زمان را مدیریت کنید.",
    "r.customers": "مشتریان فروشگاه و تیکت‌های آن‌ها.",
    "r.reps": "نمایندگان زیرمجموعه و قیمت فروش به آن‌ها.",
    "r.sales": "پلن‌های فروش، سفارش‌ها و رسیدهای پرداخت.",
    "r.rewards": "تخفیف‌ها، کد هدیه، کش‌بک، باشگاه مشتریان و کمپین‌ها.",
    "r.reports": "داشبورد، گزارش مالی، آمار، رفتار کاربران و کار کارکنان.",
    "r.account": "اطلاعات ورود، کیف پول، تمدید و بسته‌های حجم/کاربر.",
    "r.broadcast": "مخاطبان پیام را انتخاب کنید:",
}
# The support menu already shows an editable setting under its title.
CAPTION_SETTING_OVERRIDES: dict[str, str] = {"c.support": "support_text"}


def title_setting_key(screen_id: str) -> str:
    return "screen_title_" + screen_id.replace(".", "_")


def caption_setting_key(screen_id: str) -> str:
    return CAPTION_SETTING_OVERRIDES.get(screen_id) or "screen_caption_" + screen_id.replace(".", "_")


def screen_text_defaults() -> dict[str, str]:
    titles = {title_setting_key(sid): title for sid, title in SCREEN_TITLE_DEFAULTS.items()}
    captions = {caption_setting_key(sid): text for sid, text in SCREEN_CAPTION_DEFAULTS.items()}
    return {**titles, **captions}


def has_title(screen_id: str) -> bool:
    return screen_id in SCREEN_TITLE_DEFAULTS


def has_caption(screen_id: str) -> bool:
    return screen_id in SCREEN_CAPTION_DEFAULTS or screen_id in CAPTION_SETTING_OVERRIDES


def can_hide_caption(screen_id: str) -> bool:
    return screen_id in SCREEN_CAPTION_DEFAULTS


def screen_title_raw(ui: dict[str, str] | None, screen_id: str) -> str:
    """The stored title (plain or packed with premium emoji), or the default when blank."""
    stored = (ui or {}).get(title_setting_key(screen_id)) or ""
    return stored if unpack_rich_text(stored)[0].strip() else SCREEN_TITLE_DEFAULTS[screen_id]


def screen_title(ui: dict[str, str] | None, screen_id: str) -> str:
    """The title as plain text (premium emoji show as their regular emoji)."""
    return unpack_rich_text(screen_title_raw(ui, screen_id))[0].strip()


def screen_title_html(ui: dict[str, str] | None, screen_id: str) -> str:
    """The title as escaped HTML with premium emoji, for ``format_message`` cards."""
    text, entities = unpack_rich_text(screen_title_raw(ui, screen_id))
    return custom_emoji_html(text, entities).strip()


def screen_heading(ui: dict[str, str] | None, screen_id: str) -> str:
    """HTML heading in the menus' «🛠 <b>پنل ادمین</b>» shape, premium emoji included."""
    return icon_heading_html(screen_title_raw(ui, screen_id))


def screen_caption_raw(ui: dict[str, str] | None, screen_id: str) -> str:
    """The stored caption, or the default when blank; ``CAPTION_HIDDEN`` when hidden."""
    stored = (ui or {}).get(caption_setting_key(screen_id)) or ""
    if unpack_rich_text(stored)[0].strip():
        return stored
    return SCREEN_CAPTION_DEFAULTS.get(screen_id, "")


def screen_caption(ui: dict[str, str] | None, screen_id: str) -> str:
    """The caption as escaped HTML with premium emoji; empty when hidden or unset."""
    text, entities = unpack_rich_text(screen_caption_raw(ui, screen_id))
    if text.strip() == CAPTION_HIDDEN:
        return ""
    return custom_emoji_html(text, entities).strip()


def screen_caption_plain(ui: dict[str, str] | None, screen_id: str) -> str:
    text = unpack_rich_text(screen_caption_raw(ui, screen_id))[0].strip()
    return "" if text == CAPTION_HIDDEN else text


def with_caption(*parts: str) -> str:
    """Join message lines, leaving out empty ones (a hidden caption leaves no blank line)."""
    return "\n".join(part for part in parts if part)


def validate_screen_title(text: str) -> str:
    """Return the cleaned title or raise ValueError with a message for the editor."""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("تیتر نمی‌تواند خالی باشد.")
    if "\n" in raw:
        raise ValueError("تیتر باید یک خط باشد.")
    title = " ".join(raw.split())
    if len(title) > TITLE_MAX_LENGTH:
        raise ValueError(f"تیتر حداکثر {TITLE_MAX_LENGTH} کاراکتر است.")
    if _FORBIDDEN_CHARS & set(title):
        raise ValueError("تیتر نمی‌تواند < یا > یا & داشته باشد.")
    return title


def validate_screen_caption(text: str) -> str:
    """Return the caption to store or raise ValueError with a message for the editor."""
    caption = (text or "").strip()
    if not caption:
        raise ValueError("توضیح نمی‌تواند خالی باشد؛ برای پنهان کردن، دکمهٔ «نمایش نده» را بزنید.")
    if len(caption) > CAPTION_MAX_LENGTH:
        raise ValueError(f"توضیح حداکثر {CAPTION_MAX_LENGTH} کاراکتر است.")
    if caption.count("\n") >= CAPTION_MAX_LINES:
        raise ValueError(f"توضیح حداکثر {CAPTION_MAX_LINES} خط است.")
    return caption


def stored_text(cleaned: str, raw: str, entities: Sequence[MessageEntity] | None) -> str:
    """What to save for an edited title or caption: packed with its premium emoji when the
    person's text was kept as sent, so the emoji offsets still point at the right characters."""
    if first_custom_emoji_id(entities) and cleaned == (raw or "").strip():
        return pack_rich_text(raw, entities)
    return cleaned


# ── Web panel: the «تیتر و توضیح منوها» settings tab ─────────────────────────

SCREEN_TEXT_TAB = "screens"
EDITOR_SWITCH_GROUP = "حالت ویرایش منوها در ربات"
_AUDIENCE_GROUPS = (
    ("c.", "تیتر و توضیح منوهای مشتری"),
    ("a.", "تیتر و توضیح منوهای ادمین"),
    ("r.", "تیتر و توضیح منوهای نماینده"),
)
_TITLE_HINT = "یک خط، حداکثر 64 کاراکتر، بدون < و > و &. خالی = تیتر پیش‌فرض."
_CAPTION_HINT = "زیر تیتر نمایش داده می‌شود. خالی = متن پیش‌فرض؛ فقط «-» = نمایش نده."


def is_screen_text_key(key: str) -> bool:
    return str(key or "").startswith(SCREEN_TEXT_KEY_PREFIXES)


def screen_text_setting_groups() -> dict[str, list[tuple[str, str, str, str]]]:
    """Settings groups for the web tab: the editor switch, then each audience's menus."""
    groups: dict[str, list[tuple[str, str, str, str]]] = {
        EDITOR_SWITCH_GROUP: [
            (
                "screen_editor_enabled",
                "قابلیت ویرایش منوها",
                "toggle",
                "وقتی روشن است، ادمین (و صاحب هر فروشگاه در ربات خودش) از «✏️ حالت ویرایش منوها» متن، رنگ، تیتر و توضیح منوها را همان‌جا عوض می‌کند.",
            )
        ]
    }
    for prefix, group_name in _AUDIENCE_GROUPS:
        fields: list[tuple[str, str, str, str]] = []
        for screen_id, default_title in SCREEN_TITLE_DEFAULTS.items():
            if not screen_id.startswith(prefix):
                continue
            fields.append((title_setting_key(screen_id), f"{default_title} — تیتر", "text", _TITLE_HINT))
            if screen_id in SCREEN_CAPTION_DEFAULTS:
                fields.append((caption_setting_key(screen_id), f"{default_title} — توضیح", "textarea", _CAPTION_HINT))
        groups[group_name] = fields
    return groups


def platform_only_screen_text_keys() -> frozenset[str]:
    """What a shop may not change: admin menus and the editor switch."""
    keys = {"screen_editor_enabled"}
    for screen_id in SCREEN_TITLE_DEFAULTS:
        if screen_id.startswith("a."):
            keys.add(title_setting_key(screen_id))
            if screen_id in SCREEN_CAPTION_DEFAULTS:
                keys.add(caption_setting_key(screen_id))
    return frozenset(keys)


def validate_screen_text_settings(payload: dict[str, str]) -> None:
    """Check titles and captions saved from the web panel; raise ValueError naming the menu."""
    captions = {caption_setting_key(sid): sid for sid in SCREEN_CAPTION_DEFAULTS}
    titles = {title_setting_key(sid): sid for sid in SCREEN_TITLE_DEFAULTS}
    for key, value in payload.items():
        plain = unpack_rich_text(value)[0].strip()
        if not plain:
            continue
        try:
            if key in titles:
                validate_screen_title(plain)
            elif key in captions and plain != CAPTION_HIDDEN:
                validate_screen_caption(plain)
        except ValueError as exc:
            menu = SCREEN_TITLE_DEFAULTS[titles.get(key) or captions[key]]
            raise ValueError(f"{menu}: {exc}") from exc
