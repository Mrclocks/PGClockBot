"""One question to the assistant: exact finds and known requests without AI, else the model with its tools.

Nothing runs between questions. A person has one question in work at a time, the whole process at most
``PARALLEL_ANSWERS``, and every answer ends within ``ANSWER_SECONDS``. No database session is open while
a provider is working. A prepared change is applied by a tap or by a typed «تأیید», never by a model.
"""

from __future__ import annotations

import asyncio
import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import py_compat
from app.db.models import BotUser
from app.py_compat import StrEnum
from app.services.assistant_actions import ActionStatus, Asker, decide
from app.services.assistant_cards import Card, CardKind, unique_cards
from app.services.assistant_history import ChatLine, as_turns, keep_lines, load_chat
from app.services.assistant_loop import FOUND_ONE, Spent, ask_models
from app.services.assistant_models import load_targets
from app.services.assistant_privacy import latin_digits, without_secrets
from app.services.assistant_prompt import page_note, time_note
from app.services.assistant_providers import ProviderError, Turn
from app.services.assistant_queries import ToolScope, person_name
from app.services.assistant_settings import load_config
from app.services.assistant_shortcuts import find_shortcut
from app.services.assistant_suggestions import Suggestion, focused_customer, starters, suggest
from app.services.assistant_tools import run_directly
from app.services.assistant_usage import MonthUsage, add_usage, load_usage
from app.services.command_data_search import DataKind, DataScope, is_subscription_link, search_data
from app.services.list_query import fold_search_text
from app.services.numbers import to_fa_digits
from app.services.url_safety import UnsafeUrlError
from app.services.users_ops import scoped_users_where

QUESTION_MAX = 1000
HISTORY_MESSAGES = 8
# How far back a question counts as just asked, so it is not suggested again.
ASKED_LINES = 6
PARALLEL_ANSWERS = 4
# Below the usual 60 seconds after which a web server in front of the panel gives up.
ANSWER_SECONDS = 55

OFF = "دستیار خاموش است."
BUSY = "هنوز دارم به پیام قبلی جواب می‌دهم؛ چند لحظه صبر کنید."
CROWDED = "الان چند درخواست هم‌زمان در کار است؛ کمی بعد دوباره بفرستید."
NEEDS_MODEL = "هنوز مدلی وصل نشده است؛ از «تنظیمات دستیار» یک مدل اضافه کنید."
LIMIT_REACHED = "سقف مصرف این ماه پر شده است؛ از «تنظیمات دستیار» می‌شود آن را بالا برد."
TOO_LATE = "جواب خیلی طول کشید؛ کوتاه‌تر بپرسید یا دوباره امتحان کنید."
EMPTY = "چیزی بنویسید تا پیدا کنم."
FOUND_MANY = "{} مورد پیدا شد؛ کدام؟"
FOUND_NONE = "چیزی با این مشخصات پیدا نشد."
TOO_LONG = f"پیام بلند است؛ حداکثر {to_fa_digits(QUESTION_MAX)} حرف."

# «سفارش ۱۲۳» or «#123», and a lone number of a Telegram id or phone: found by us, without a model.
_ORDER_RE = re.compile(r"(?:#|سفارش\s*(?:شماره\s*|شمارهٔ\s*)?#?)\s*(\d{1,9})")
_NUMBER_RE = re.compile(r"\+?\d{5,15}")
_HANDLE_RE = re.compile(r"@\w{4,32}")
_PUNCTUATION_RE = re.compile(r"[^\w\s]")
_YES = frozenset({"تایید", "تأیید", "تایید کن", "تأیید کن", "بله", "اره", "آره", "انجام بده", "انجامش بده", "ok", "yes"})
_NO = frozenset({"نه", "لغو", "لغو کن", "نمیخوام", "نمی خوام", "انصراف", "no"})
_CARD_KINDS: dict[DataKind, CardKind] = {
    DataKind.CUSTOMER: CardKind.CUSTOMER, DataKind.LINK_OWNER: CardKind.CUSTOMER,
    DataKind.RESELLER: CardKind.RESELLER, DataKind.ORDER: CardKind.ORDER,
}


class Problem(StrEnum):
    OFF = "off"
    SETUP = "setup"
    LIMIT = "limit"
    BUSY = "busy"
    INPUT = "input"
    PROVIDER = "provider"


class AssistantProblem(Exception):
    """Why there is no answer; ``str()`` is a safe Persian message."""

    def __init__(self, kind: Problem, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True, slots=True)
class Answer:
    text: str
    cards: tuple[Card, ...]
    chat_key: str = ""
    # Shown once under the answer: the backup answered, or the month's limit is near.
    notice: str = ""


@dataclass(frozen=True, slots=True)
class _Question:
    text: str
    customer_id: int
    # This chat's last lines, oldest first.
    history: list[ChatLine]


_in_work: set[str] = set()


@asynccontextmanager
async def _one_at_a_time(actor_key: str) -> AsyncIterator[None]:
    """Refuse a second question of the same person and one over the shared cap; nothing queues."""
    if actor_key in _in_work:
        raise AssistantProblem(Problem.BUSY, BUSY)
    if len(_in_work) >= PARALLEL_ANSWERS:
        raise AssistantProblem(Problem.BUSY, CROWDED)
    _in_work.add(actor_key)
    try:
        yield
    finally:
        _in_work.discard(actor_key)


def new_chat_key() -> str:
    return secrets.token_hex(8)


def _exact_query(question: str) -> str | None:
    """What to look up directly when the whole message is a link, an order number, an id or a username."""
    if is_subscription_link(question):
        return question
    text = latin_digits(question).strip()
    order = _ORDER_RE.fullmatch(text)
    if order:
        return f"#{order.group(1)}"
    return text if _NUMBER_RE.fullmatch(text) or _HANDLE_RE.fullmatch(text) else None


async def _find_exactly(session: AsyncSession, scope: ToolScope, query: str) -> Answer:
    platform = scope.shop_id is None
    hits = await search_data(session, query, DataScope(scope.shop_id, customers=True, resellers=platform, orders=True))
    cards = unique_cards(Card(_CARD_KINDS[hit.kind], hit.label, hit.detail, entity_id=hit.entity_id) for hit in hits)
    if not cards:
        return Answer(FOUND_NONE, ())
    return Answer(FOUND_ONE if len(cards) == 1 else FOUND_MANY.format(to_fa_digits(len(cards))), cards)


async def _page_context(session: AsyncSession, scope: ToolScope, customer_id: int) -> str:
    """A note about the customer whose page is open, only when that customer belongs to this shop."""
    user = await session.scalar(select(BotUser).where(BotUser.id == customer_id, scoped_users_where(scope.shop_id)))
    return page_note(int(user.id), person_name(user)) if user else ""


def _limit_notice(usage: MonthUsage) -> str:
    return f"{to_fa_digits(usage.percent)}٪ از سقف مصرف این ماه استفاده شده است." if usage.is_near_full else ""


async def _answer_with_ai(
    sessions: async_sessionmaker[AsyncSession], asker: Asker, question: _Question, limit: int
) -> Answer:
    shop_id = asker.scope.shop_id
    async with sessions() as session:
        targets = await load_targets(session, shop_id=shop_id)
        usage = await load_usage(session, shop_id=shop_id, limit=limit)
        note = await _page_context(session, asker.scope, question.customer_id) if question.customer_id else ""
    if not targets:
        raise AssistantProblem(Problem.SETUP, NEEDS_MODEL)
    if usage.is_full:
        raise AssistantProblem(Problem.LIMIT, LIMIT_REACHED)
    note = time_note(datetime.now(timezone.utc)) + note
    turns = [*as_turns(question.history), Turn(user_text=note + without_secrets(question.text))]
    spent = Spent()
    try:
        async with py_compat.timeout(ANSWER_SECONDS):
            answer = await ask_models(sessions, targets, asker, turns, spent)
    except (TimeoutError, asyncio.TimeoutError):
        raise AssistantProblem(Problem.PROVIDER, TOO_LATE) from None
    except (ProviderError, UnsafeUrlError) as exc:
        raise AssistantProblem(Problem.PROVIDER, str(exc)) from None
    finally:
        if spent.requests:
            async with sessions() as session:
                await add_usage(session, shop_id=shop_id, tokens=spent.tokens, requests=spent.requests)
                usage = await load_usage(session, shop_id=shop_id, limit=limit)
    backup = f"مدل اصلی جواب نداد و بکاپ جواب داد. {answer.main_problem}" if answer.main_problem else ""
    return Answer(answer.text, answer.cards, notice=backup or _limit_notice(usage))


def _customer_in_view(question: _Question) -> int:
    """The customer «این مشتری» means: the open page's, else the one the last answer was about."""
    return question.customer_id or (focused_customer(question.history[-1].cards) if question.history else 0)


async def _answer_known(sessions: async_sessionmaker[AsyncSession], asker: Asker, question: _Question) -> Answer | None:
    """A common request answered by its tool directly; None when the message is not one."""
    shortcut = find_shortcut(question.text)
    if shortcut is None:
        return None
    arguments = dict(shortcut.arguments)
    if shortcut.for_customer:
        arguments["customer_id"] = _customer_in_view(question)
        if not arguments["customer_id"]:
            return None
    try:
        text, cards = await run_directly(sessions, asker, shortcut.tool, arguments)
    except ValueError as exc:
        raise AssistantProblem(Problem.PROVIDER, str(exc)) from None
    return Answer(text, cards)


async def decide_change(
    sessions: async_sessionmaker[AsyncSession], asker: Asker, action_id: int, *, approve: bool
) -> Card:
    """Apply or drop one prepared change; raises ``ValueError`` with why it cannot be decided any more."""
    async with sessions() as session:
        if not (await load_config(session)).enabled:
            raise AssistantProblem(Problem.OFF, OFF)
    return await decide(sessions, asker, action_id, approve=approve)


async def _answer_decision(sessions: async_sessionmaker[AsyncSession], asker: Asker, question: _Question) -> Answer | None:
    """A typed «تأیید» or «لغو» for the one change the last answer prepared; None when it is not that."""
    word = " ".join(_PUNCTUATION_RE.sub(" ", fold_search_text(question.text)).split())
    if word not in _YES | _NO or not question.history:
        return None
    waiting = [
        card.entity_id for card in question.history[-1].cards
        if card.kind is CardKind.ACTION and card.target == ActionStatus.PENDING.value
    ]
    if len(waiting) != 1:
        return None
    try:
        card = await decide(sessions, asker, waiting[0], approve=word in _YES)
    except ValueError as exc:
        raise AssistantProblem(Problem.INPUT, str(exc)) from None
    return Answer(f"{card.badge}.", (card,))


async def suggestions_for(
    session: AsyncSession, asker: Asker, *, chat_key: str, page: str, customer_id: int
) -> list[Suggestion]:
    """What to offer next to someone looking at ``page`` after this chat's last lines."""
    lines = await load_chat(session, asker, chat_key, limit=ASKED_LINES) if chat_key else []
    cards = lines[-1].cards if lines else ()
    return await suggest(
        session, asker.scope, page=page, has_customer=bool(customer_id or focused_customer(cards)), cards=cards,
        asked=[line.text for line in lines if not line.is_answer],
    )


async def starters_for(session: AsyncSession, asker: Asker, *, page: str, customer_id: int) -> list[Suggestion]:
    """The first questions an empty chat offers someone looking at ``page``."""
    return await starters(session, asker.scope, page=page, has_customer=bool(customer_id))


async def _answer(
    sessions: async_sessionmaker[AsyncSession], asker: Asker, question: _Question, limit: int
) -> Answer:
    exact = _exact_query(question.text)
    if exact:
        async with sessions() as session:
            return await _find_exactly(session, asker.scope, exact)
    return (
        await _answer_decision(sessions, asker, question) or await _answer_known(sessions, asker, question)
        or await _answer_with_ai(sessions, asker, question, limit)
    )


async def ask(
    sessions: async_sessionmaker[AsyncSession], asker: Asker, question: str, *, chat_key: str = "", customer_id: int = 0
) -> Answer:
    """Answer one message; raises ``AssistantProblem`` when it cannot.

    The caller has already checked that ``asker`` may use the assistant for ``asker.scope``.
    """
    text = question.replace("\x00", "").strip()
    if not text:
        raise AssistantProblem(Problem.INPUT, EMPTY)
    if len(text) > QUESTION_MAX:
        raise AssistantProblem(Problem.INPUT, TOO_LONG)
    key = chat_key or new_chat_key()
    async with _one_at_a_time(asker.actor_key):
        async with sessions() as session:
            config = await load_config(session)
            if not config.enabled:
                raise AssistantProblem(Problem.OFF, OFF)
            history = await load_chat(session, asker, key, limit=HISTORY_MESSAGES)
        answer = await _answer(sessions, asker, _Question(text, customer_id, history), config.monthly_tokens)
        async with sessions() as session:
            # Switched off or erased while the answer was on its way: nothing of it is stored.
            if (await load_config(session)).enabled:
                await keep_lines(session, asker, key, question=text, answer=answer.text, cards=answer.cards)
    return replace(answer, chat_key=key)
