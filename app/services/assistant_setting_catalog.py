"""The bot settings the assistant may read and, after a confirmation, change.

Built from the same catalogue the settings pages use. Only switches, bounded numbers and fixed choices have
a readable value here; texts, card numbers, tokens and passwords are found by name and never read.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.py_compat import StrEnum
from app.services.bot_setting_values import NUMBER_BOUNDS, SELECT_OPTIONS, ZERO_MEANINGS, parse_number_setting, select_label
from app.services.list_query import fold_search_text
from app.services.numbers import to_fa_digits
from app.services.quick_switches import TRIAL_KEY
from app.services.users import DEFAULT_SETTINGS, SETTING_GROUPS, SETTING_RISK_NOTES, get_setting_values, on

SETTING_NOT_FOUND = "این تنظیم پیدا نشد؛ اول با find_settings کلیدش را پیدا کن."
SETTING_NOT_EDITABLE = "این تنظیم فقط از صفحهٔ خودش عوض می‌شود."
ON_LABEL, OFF_LABEL = "روشن", "خاموش"
_ON_WORDS = frozenset({"1", "on", "true", "yes", "روشن", "فعال"})
_OFF_WORDS = frozenset({"0", "off", "false", "no", "خاموش", "غیرفعال", "غیر فعال"})
# Switches that put the server's own secrets into a file: only their own page, with its warning, turns them on.
_OWN_PAGE_ONLY = frozenset({*SETTING_RISK_NOTES, "backup_include_env_scheduled"})
# On a menu of its own rather than in a settings group.
_TRIAL_GROUP = {"اکانت تست": [(TRIAL_KEY, "اکانت تست رایگان", "toggle", "")]}
# Labels and colours of the bot's buttons: hundreds of texts that only repeat the names of real settings.
_BUTTON_KEYS = ("btn_",)
# Too general to tell one setting from another.
_COMMON_WORDS = frozenset({"تنظیم", "تنظیمات", "گزینه", "مقدار", "را", "رو", "کن", "ربات", "برای", "از", "در", "و", "به"})


class SettingKind(StrEnum):
    SWITCH = "switch"
    NUMBER = "number"
    CHOICE = "choice"
    # Found by name only; the value is never read.
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class SettingInfo:
    key: str
    label: str
    group: str
    kind: SettingKind
    search_text: str

    @property
    def title(self) -> str:
        """The label with its group when the label alone says too little, such as «فعال»."""
        return self.label if len(self.label.split()) > 1 else f"{self.group}: {self.label}"


def _kind_of(key: str, raw_kind: str) -> SettingKind:
    if key in _OWN_PAGE_ONLY:
        return SettingKind.OTHER
    if raw_kind == "toggle":
        return SettingKind.SWITCH
    if raw_kind == "number" and key in NUMBER_BOUNDS:
        return SettingKind.NUMBER
    if raw_kind == "select" and len(SELECT_OPTIONS.get(key) or ()) > 1:
        return SettingKind.CHOICE
    return SettingKind.OTHER


def _build() -> dict[str, SettingInfo]:
    found: dict[str, SettingInfo] = {}
    for group, fields in (*_TRIAL_GROUP.items(), *SETTING_GROUPS.items()):
        for key, label, kind, *rest in fields:
            if key.startswith(_BUTTON_KEYS):
                continue
            about = rest[0] if rest and isinstance(rest[0], str) else ""
            text = fold_search_text(f"{group} {label} {about}")
            found.setdefault(key, SettingInfo(key, label, group, _kind_of(key, kind), text))
    return found


SETTINGS: dict[str, SettingInfo] = _build()


def search_settings(query: str) -> list[SettingInfo]:
    """The settings that share the most words with ``query``: an equal name first, then those with a readable value."""
    words = [word for word in fold_search_text(query).split() if word not in _COMMON_WORDS]
    if not words:
        return []
    phrase = "".join(words)

    def score(info: SettingInfo) -> tuple[int, bool, bool, int, int]:
        label = fold_search_text(info.label)
        named = "".join(word for word in label.split() if word not in _COMMON_WORDS)
        return (
            sum(word in info.search_text for word in words), phrase == named, info.kind is not SettingKind.OTHER,
            sum(word in label for word in words), -len(label),
        )

    scored = [(score(info), info) for info in SETTINGS.values()]
    best = max(points[0] for points, _info in scored)
    if not best:
        return []
    return [info for points, info in sorted(scored, key=lambda row: row[0], reverse=True) if points[0] == best]


def setting_named(name: str) -> SettingInfo:
    """The setting with this key; raises ``ValueError`` with what to do instead."""
    info = SETTINGS.get(name.strip())
    if info is None:
        raise ValueError(SETTING_NOT_FOUND)
    return info


async def load_values(session: AsyncSession, infos: list[SettingInfo]) -> dict[str, str]:
    """The stored value of each setting, or the default the bot uses while nothing is stored."""
    if not infos:
        return {}
    return await get_setting_values(session, {info.key: str(DEFAULT_SETTINGS.get(info.key) or "") for info in infos})


def value_label(info: SettingInfo, raw: str | None) -> str:
    """The stored value as a person reads it; empty for a setting whose value is never read."""
    if info.kind is SettingKind.SWITCH:
        return ON_LABEL if on(raw) else OFF_LABEL
    if info.kind is SettingKind.NUMBER:
        return ZERO_MEANINGS.get(info.key, "۰") if str(raw or "0") == "0" else to_fa_digits(raw)
    return select_label(info.key, raw) if info.kind is SettingKind.CHOICE else ""


def allowed_values(info: SettingInfo) -> str:
    """What the model may write for this setting."""
    if info.kind is SettingKind.SWITCH:
        return "on, off"
    if info.kind is SettingKind.NUMBER:
        low, high = NUMBER_BOUNDS[info.key]
        return f"{low} to {high}"
    if info.kind is SettingKind.CHOICE:
        return ", ".join(f"{value} ({label})" for value, label in SELECT_OPTIONS[info.key])
    return ""


def parse_value(info: SettingInfo, text: str) -> str:
    """The stored form of a value; raises ``ValueError`` naming the allowed ones."""
    folded = fold_search_text(text)
    if info.kind is SettingKind.SWITCH:
        if folded in _ON_WORDS | _OFF_WORDS:
            return "1" if folded in _ON_WORDS else "0"
    elif info.kind is SettingKind.NUMBER:
        return parse_number_setting(info.key, text)
    elif info.kind is SettingKind.CHOICE:
        for value, label in SELECT_OPTIONS[info.key]:
            if folded in (fold_search_text(value), fold_search_text(label)):
                return value
    else:
        raise ValueError(SETTING_NOT_EDITABLE)
    raise ValueError(f"value: allowed values: {allowed_values(info)}")
