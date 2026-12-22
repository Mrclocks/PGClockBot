"""PasarGuard settings as a form in one bot message: sections, one-tap choices, typed values and one save.

A feature declares a ``PgForm``: ``load`` checks the person and returns a ``FormView``, ``save`` checks again and
writes. The values carry the names of the web form, so both go through the same services and the same rules. The
draft lives in the person's own chat state; its buttons carry its random token, so a button of an older form does
nothing. ``handlers/pg_forms_bot`` runs the taps.
"""

from __future__ import annotations

import html
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.bot import keyboards as kb
from app.bot.nav_input import CLEAR_ANSWER, ZERO_SUFFIX, QuickAnswer
from app.bot.pg_actor import PgContext
from app.services.numbers import to_fa_digits

ROOT = "pgf"
TEXT, TOGGLE, CHOICE, MULTI = "text", "toggle", "choice", "multi"
CHECKED = "1"
# A choice with this many options or fewer switches in place; more open a picker.
CYCLE_MAX = 3
PICKER_PAGE = 24
SHOWN_MAX = 60
EMPTY = "—"
SECRET_SET = "وارد شد"


@dataclass(frozen=True, slots=True)
class Option:
    """``value`` is stored in the field; in a ``MULTI`` field it is the name posted with ``on`` when ticked."""

    value: str
    label: str
    on: str = CHECKED


@dataclass(frozen=True, slots=True)
class Field:
    name: str
    label: str
    kind: str = TEXT
    options: tuple[Option, ...] = ()
    hint: str = ""
    # What an empty value means on the screen («بدون سقف», «پورت اینباند»).
    empty: str = EMPTY
    unit: str = ""
    quick: tuple[QuickAnswer, ...] = ()
    can_clear: bool = False
    is_secret: bool = False
    # Shown only while another field has one of these values.
    when: tuple[str, tuple[str, ...]] | None = None


@dataclass(frozen=True, slots=True)
class Section:
    title: str
    fields: tuple[Field, ...]


@dataclass(frozen=True, slots=True)
class FormView:
    title: str
    values: dict[str, str]
    sections: tuple[Section, ...]
    back: str
    save_label: str = "✅ ذخیره"
    note: str = ""


@dataclass(frozen=True, slots=True)
class Saved:
    text: str
    # Where the button under the result leads, and what it says; empty for «بازگشت» to the form's own screen.
    next_callback: str = ""
    next_label: str = ""


@dataclass(frozen=True, slots=True)
class PgForm:
    key: str
    load: Callable[[PgContext, int], Awaitable[FormView]]
    save: Callable[[PgContext, int, dict[str, str]], Awaitable[Saved]]


FORMS: dict[str, PgForm] = {}


def register_form(form: PgForm) -> PgForm:
    if not form.key.isalpha() or len(form.key) > 8 or form.key in FORMS:
        raise ValueError(f"invalid form key: {form.key!r}")
    FORMS[form.key] = form
    return form


def open_callback(key: str, object_id: int = 0) -> str:
    return f"{ROOT}:o:{key}:{int(object_id)}"


@dataclass(slots=True)
class Draft:
    """An open form in the chat state."""

    key: str
    object_id: int
    token: str
    view: FormView
    # The field a typed value goes to.
    typing: tuple[int, int] | None = None
    values: dict[str, str] = field(default_factory=dict)

    def dump(self) -> dict[str, Any]:
        return asdict(self)

    def field_at(self, section: int, position: int) -> Field | None:
        if section < len(self.view.sections) and position < len(self.view.sections[section].fields):
            found = self.view.sections[section].fields[position]
            return found if is_shown(found, self.values) else None
        return None


def _field_from(data: Mapping[str, Any]) -> Field:
    when = data["when"]
    return Field(**{
        **data, "options": tuple(Option(**option) for option in data["options"]),
        "quick": tuple(QuickAnswer(**answer) for answer in data["quick"]),
        "when": (when[0], tuple(when[1])) if when else None,
    })


def draft_from(data: Mapping[str, Any] | None) -> Draft | None:
    if not data:
        return None
    view = data["view"]
    sections = tuple(Section(row["title"], tuple(map(_field_from, row["fields"]))) for row in view["sections"])
    typing = data["typing"]
    return Draft(**{**data, "view": FormView(**{**view, "sections": sections}), "typing": tuple(typing) if typing else None})


def is_shown(item: Field, values: Mapping[str, str]) -> bool:
    return item.when is None or values.get(item.when[0], "") in item.when[1]


def _short(text: str) -> str:
    return text if len(text) <= SHOWN_MAX else f"{text[:SHOWN_MAX]}…"


def opens_picker(item: Field) -> bool:
    return item.kind == MULTI or (item.kind == CHOICE and not 0 < len(item.options) <= CYCLE_MAX)


def value_text(item: Field, values: Mapping[str, str]) -> str:
    """The field's value as people read it, not escaped."""
    if item.kind == MULTI:
        return _short("، ".join(option.label for option in item.options if values.get(option.value))) or item.empty
    value = values.get(item.name, "")
    if item.kind == TOGGLE:
        return "روشن" if value else "خاموش"
    if item.kind == CHOICE:
        return next((option.label for option in item.options if option.value == value), value or item.empty)
    if not value:
        return item.empty
    if item.is_secret:
        return SECRET_SET
    # «نامحدود», not «0 گیگ»: a value with an answer of its own reads as that answer.
    answer = next((answer for answer in item.quick if answer.value == value), None)
    if answer is not None:
        return answer.label.removesuffix(ZERO_SUFFIX)
    return f"{to_fa_digits(_short(value))} {item.unit}" if item.unit else _short(value)


def tick(item: Field, values: dict[str, str], option: Option) -> None:
    values[option.value] = "" if values.get(option.value) else option.on


def next_choice(item: Field, values: Mapping[str, str]) -> str:
    known = [option.value for option in item.options]
    current = values.get(item.name, "")
    return known[(known.index(current) + 1) % len(known)] if current in known else known[0]


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def _field_button(item: Field, values: Mapping[str, str], data: str) -> InlineKeyboardButton:
    if item.kind == TOGGLE:
        return _button(f"{'✅' if values.get(item.name) else '⬜'} {item.label}", data)
    if item.kind == CHOICE and not opens_picker(item):
        return _button(f"🔁 {item.label}", data)
    return _button(f"{'✏️' if item.kind == TEXT else '📋'} {item.label}", data)


def _section_lines(draft: Draft, section: Section) -> list[str]:
    lines = []
    for item in section.fields:
        if is_shown(item, draft.values):
            lines.append(f"• {html.escape(item.label)}: <b>{html.escape(value_text(item, draft.values))}</b>")
            if item.hint:
                lines.append(f"  <i>{html.escape(item.hint)}</i>")
    return lines


def _section_buttons(draft: Draft, index: int) -> list[list[InlineKeyboardButton]]:
    buttons = [
        _field_button(item, draft.values, f"{ROOT}:{draft.token}:t:{index}:{position}")
        for position, item in enumerate(draft.view.sections[index].fields) if is_shown(item, draft.values)
    ]
    return kb.pack_long_list(buttons)


def _head(draft: Draft, *more: str) -> list[str]:
    return [f"<b>{html.escape(' › '.join((draft.view.title, *more)))}</b>", ""]


def home_screen(draft: Draft) -> tuple[str, InlineKeyboardMarkup]:
    """The form: its only section, or the list of its sections, with the save button."""
    view, lines = draft.view, _head(draft)
    if view.note:
        lines += [html.escape(view.note), ""]
    if len(view.sections) == 1:
        lines += _section_lines(draft, view.sections[0])
        rows = _section_buttons(draft, 0)
    else:
        lines.append("هر بخش را باز کنید و در پایان ذخیره را بزنید.")
        rows = kb.pack_long_list([
            _button(section.title, f"{ROOT}:{draft.token}:s:{index}") for index, section in enumerate(view.sections)
        ])
    rows += [[_button(view.save_label, f"{ROOT}:{draft.token}:ok")], [kb.back_button(None, view.back)]]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def section_screen(draft: Draft, index: int) -> tuple[str, InlineKeyboardMarkup]:
    if len(draft.view.sections) == 1:
        return home_screen(draft)
    section = draft.view.sections[index]
    rows = [*_section_buttons(draft, index), [kb.back_button(None, f"{ROOT}:{draft.token}:h")]]
    return "\n".join(_head(draft, section.title) + _section_lines(draft, section)), InlineKeyboardMarkup(inline_keyboard=rows)


def picker_screen(draft: Draft, section: int, position: int, page: int) -> tuple[str, InlineKeyboardMarkup]:
    """The options of one field, a page at a time; ``MULTI`` stays open for more ticks."""
    item, base = draft.view.sections[section].fields[position], f"{ROOT}:{draft.token}"
    last = max(0, len(item.options) - 1) // PICKER_PAGE
    page = min(max(0, page), last)
    rows = []
    for index, option in list(enumerate(item.options))[page * PICKER_PAGE:(page + 1) * PICKER_PAGE]:
        if item.kind == MULTI:
            mark = "✅ " if draft.values.get(option.value) else "⬜ "
        else:
            mark = "🔘 " if draft.values.get(item.name, "") == option.value else ""
        rows.append([_button(f"{mark}{option.label}", f"{base}:c:{section}:{position}:{index}")])
    pager = [
        _button(label, f"{base}:p:{section}:{position}:{target}")
        for label, target, exists in (("◀️ قبل", page - 1, page > 0), ("بعد ▶️", page + 1, page < last)) if exists
    ]
    rows += [pager] if pager else []
    rows.append([kb.back_button(None, f"{base}:s:{section}")])
    lines = _head(draft, item.label)
    lines.append("گزینه‌ها را بزنید و بعد برگردید." if item.kind == MULTI else "یکی را انتخاب کنید.")
    if item.hint:
        lines.append(html.escape(item.hint))
    if not item.options:
        lines.append("گزینه‌ای در دسترس نیست.")
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def prompt_text(draft: Draft, item: Field) -> str:
    lines = _head(draft, item.label)
    lines.append("مقدار تازه را بفرستید." + (f" واحد: {html.escape(item.unit)}" if item.unit else ""))
    if item.hint:
        lines.append(html.escape(item.hint))
    if not item.is_secret:
        lines.append(f"الان: <b>{html.escape(value_text(item, draft.values))}</b>")
    return "\n".join(lines)


def prompt_answers(item: Field) -> tuple[QuickAnswer, ...]:
    if not item.can_clear:
        return item.quick
    label = CLEAR_ANSWER.label if item.empty == EMPTY else item.empty
    return (*item.quick, QuickAnswer(label, CLEAR_ANSWER.value))
