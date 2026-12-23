"""One question to the assistant: exact finds without AI, else a short loop of model and tools.

Nothing runs between questions. A person has one question in work at a time, the whole process at most
``PARALLEL_ANSWERS``, and every answer ends within ``ANSWER_SECONDS``. No database session is open while
a provider is working. When the main model fails, the question starts again on the backup: the tools
only read, so repeating them is harmless.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import py_compat
from app.db.models import AssistantMessage, BotUser
from app.py_compat import StrEnum
from app.services.assistant_cards import Card, CardKind, dump_cards, load_cards, unique_cards
from app.services.assistant_models import load_targets
from app.services.assistant_privacy import LINK_MARK, latin_digits, without_secrets
from app.services.assistant_prompt import SYSTEM_PROMPT, page_note
from app.services.assistant_providers import Completion, ModelTarget, ProviderError, ProviderFault, Turn, complete
from app.services.assistant_queries import ToolScope, person_name
from app.services.assistant_settings import load_config
from app.services.assistant_tools import TOOL_SPECS, run_call
from app.services.assistant_usage import MonthUsage, add_usage, load_usage
from app.services.command_data_search import DataKind, DataScope, is_subscription_link, search_data
from app.services.numbers import to_fa_digits
from app.services.url_safety import UnsafeUrlError
from app.services.users_ops import scoped_users_where

logger = logging.getLogger(__name__)

QUESTION_MAX = 1000
ANSWER_MAX = 3000
ROUNDS_MAX = 6
CALLS_PER_ROUND = 4
HISTORY_MESSAGES = 8
SHOWN_MESSAGES = 30
KEEP_DAYS = 30
PARALLEL_ANSWERS = 4
# Below the usual 60 seconds after which a web server in front of the panel gives up.
ANSWER_SECONDS = 55

OFF = "دستیار خاموش است."
BUSY = "هنوز دارم به پیام قبلی جواب می‌دهم؛ چند لحظه صبر کنید."
CROWDED = "الان چند درخواست هم‌زمان در کار است؛ کمی بعد دوباره بفرستید."
NEEDS_MODEL = "هنوز مدلی وصل نشده است؛ از «تنظیمات دستیار» یک مدل اضافه کنید."
LIMIT_REACHED = "سقف مصرف این ماه پر شده است؛ از «تنظیمات دستیار» می‌شود آن را بالا برد."
TOO_LATE = "جواب خیلی طول کشید؛ کوتاه‌تر بپرسید یا دوباره امتحان کنید."
NO_ANSWER = "به نتیجه نرسیدم؛ لطفاً دقیق‌تر بنویسید."
EMPTY = "چیزی بنویسید تا پیدا کنم."
FOUND_ONE = "پیدا شد:"
FOUND_MANY = "{} مورد پیدا شد؛ کدام؟"
FOUND_NONE = "چیزی با این مشخصات پیدا نشد."
TOO_LONG = f"پیام بلند است؛ حداکثر {to_fa_digits(QUESTION_MAX)} حرف."

# «سفارش ۱۲۳» or «#123», and a lone number of a Telegram id or phone: found by us, without a model.
_ORDER_RE = re.compile(r"(?:#|سفارش\s*(?:شماره\s*|شمارهٔ\s*)?#?)\s*(\d{1,9})")
_NUMBER_RE = re.compile(r"\+?\d{5,15}")
_HANDLE_RE = re.compile(r"@\w{4,32}")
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
class Asker:
    """Who asks and for which shop; ``actor_key`` separates one person's chats from everyone else's."""

    actor_key: str
    scope: ToolScope


@dataclass(frozen=True, slots=True)
class Answer:
    text: str
    cards: tuple[Card, ...]
    chat_key: str
    # Shown once under the answer: the backup answered, or the month's limit is near.
    notice: str = ""


@dataclass(frozen=True, slots=True)
class ChatLine:
    is_answer: bool
    text: str
    cards: tuple[Card, ...]


@dataclass(slots=True)
class _Spent:
    tokens: int = 0
    requests: int = 0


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
        return Answer(FOUND_NONE, (), "")
    return Answer(FOUND_ONE if len(cards) == 1 else FOUND_MANY.format(to_fa_digits(len(cards))), cards, "")


def _mine(asker: Asker, chat_key: str) -> tuple:
    shop_id = asker.scope.shop_id
    return (
        AssistantMessage.actor_key == asker.actor_key,
        AssistantMessage.chat_key == chat_key,
        AssistantMessage.shop_id.is_(None) if shop_id is None else AssistantMessage.shop_id == int(shop_id),
    )


async def load_chat(session: AsyncSession, asker: Asker, chat_key: str, *, limit: int = SHOWN_MESSAGES) -> list[ChatLine]:
    """The last lines of one of this person's chats, oldest first."""
    rows = list(await session.scalars(
        select(AssistantMessage).where(*_mine(asker, chat_key)).order_by(AssistantMessage.id.desc()).limit(limit)
    ))
    return [ChatLine(bool(row.is_answer), row.body, load_cards(row.cards)) for row in reversed(rows)]


async def last_chat_key(session: AsyncSession, asker: Asker) -> str:
    key = await session.scalar(
        select(AssistantMessage.chat_key).where(AssistantMessage.actor_key == asker.actor_key)
        .order_by(AssistantMessage.id.desc()).limit(1)
    )
    return str(key or "")


async def _keep(session: AsyncSession, asker: Asker, question: str, answer: Answer) -> None:
    """Store both lines and drop lines past ``KEEP_DAYS``; a subscription link is stored as a mark only."""
    shown = LINK_MARK if is_subscription_link(question) else question
    common = {"shop_id": asker.scope.shop_id, "actor_key": asker.actor_key, "chat_key": answer.chat_key}
    session.add(AssistantMessage(**common, is_answer=False, body=shown))
    await session.flush()
    session.add(AssistantMessage(**common, is_answer=True, body=answer.text, cards=dump_cards(answer.cards)))
    old = datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)
    await session.execute(delete(AssistantMessage).where(AssistantMessage.created_at < old))
    await session.commit()


async def _page_context(session: AsyncSession, scope: ToolScope, customer_id: int) -> str:
    """A note about the customer whose page is open, only when that customer belongs to this shop."""
    user = await session.scalar(select(BotUser).where(BotUser.id == customer_id, scoped_users_where(scope.shop_id)))
    return page_note(int(user.id), person_name(user)) if user else ""


def _history(lines: list[ChatLine]) -> list[Turn]:
    """Earlier lines as text; what an answer listed is added so «دومی» or «همین» can be understood."""
    turns = []
    for line in lines:
        text = without_secrets(line.text)
        if line.is_answer:
            listed = "; ".join(f"{c.title} ({c.kind} {c.entity_id})" for c in line.cards if c.entity_id)
            turns.append(Turn(answer_text=without_secrets(f"{text}\n[{listed}]" if listed else text)))
        else:
            turns.append(Turn(user_text=text))
    return turns


async def _run_model(
    sessions: async_sessionmaker[AsyncSession], target: ModelTarget, scope: ToolScope, turns: list[Turn], spent: _Spent
) -> tuple[str, tuple[Card, ...]]:
    """Let one model use the tools until it answers; the last cards it looked at are the ones shown."""
    steps, shown = list(turns), ()
    for _round in range(ROUNDS_MAX):
        step: Completion = await complete(target, SYSTEM_PROMPT, steps, TOOL_SPECS)
        spent.tokens += step.tokens
        spent.requests += 1
        if not step.calls:
            return step.text[:ANSWER_MAX], shown
        results = []
        cards: list[Card] = []
        for index, call in enumerate(step.calls):
            if index >= CALLS_PER_ROUND:
                raise ProviderError(ProviderFault.ANSWER)
            result, found = await run_call(sessions, scope, call)
            results.append(result)
            cards += found
        shown = unique_cards(cards) or shown
        steps += [Turn(raw=step.raw), Turn(results=tuple(results))]
    return NO_ANSWER, shown


async def _ask_models(
    sessions: async_sessionmaker[AsyncSession], targets: list[ModelTarget], scope: ToolScope, turns: list[Turn], spent: _Spent
) -> tuple[str, tuple[Card, ...], str]:
    """The first model that answers; the notice says when it was the backup."""
    problem = ""
    for index, target in enumerate(targets):
        try:
            text, cards = await _run_model(sessions, target, scope, turns, spent)
        except (ProviderError, UnsafeUrlError) as exc:
            problem = problem or str(exc)
            continue
        if text or cards:
            notice = f"مدل اصلی جواب نداد و بکاپ جواب داد. {problem}" if index and problem else ""
            return text or FOUND_ONE, cards, notice
    raise AssistantProblem(Problem.PROVIDER, problem or NO_ANSWER)


def _limit_notice(usage: MonthUsage) -> str:
    return f"{to_fa_digits(usage.percent)}٪ از سقف مصرف این ماه استفاده شده است." if usage.is_near_full else ""


async def _answer_with_ai(
    sessions: async_sessionmaker[AsyncSession], asker: Asker, question: str, chat_key: str, customer_id: int, limit: int
) -> Answer:
    shop_id = asker.scope.shop_id
    async with sessions() as session:
        targets = await load_targets(session, shop_id=shop_id)
        usage = await load_usage(session, shop_id=shop_id, limit=limit)
        history = await load_chat(session, asker, chat_key, limit=HISTORY_MESSAGES)
        note = await _page_context(session, asker.scope, customer_id) if customer_id else ""
    if not targets:
        raise AssistantProblem(Problem.SETUP, NEEDS_MODEL)
    if usage.is_full:
        raise AssistantProblem(Problem.LIMIT, LIMIT_REACHED)
    turns = [*_history(history), Turn(user_text=without_secrets(f"{note}{question}"))]
    spent = _Spent()
    try:
        async with py_compat.timeout(ANSWER_SECONDS):
            text, cards, notice = await _ask_models(sessions, targets, asker.scope, turns, spent)
    except (TimeoutError, asyncio.TimeoutError):
        raise AssistantProblem(Problem.PROVIDER, TOO_LATE) from None
    finally:
        if spent.requests:
            async with sessions() as session:
                await add_usage(session, shop_id=shop_id, tokens=spent.tokens, requests=spent.requests)
                usage = await load_usage(session, shop_id=shop_id, limit=limit)
    return Answer(text, cards, chat_key, notice or _limit_notice(usage))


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
    exact = _exact_query(text)
    async with _one_at_a_time(asker.actor_key):
        async with sessions() as session:
            config = await load_config(session)
            if not config.enabled:
                raise AssistantProblem(Problem.OFF, OFF)
            found = await _find_exactly(session, asker.scope, exact) if exact else None
        if found is not None:
            answer = Answer(found.text, found.cards, key)
        else:
            answer = await _answer_with_ai(sessions, asker, text, key, customer_id, config.monthly_tokens)
        async with sessions() as session:
            # Switched off or erased while the answer was on its way: nothing of it is stored.
            if (await load_config(session)).enabled:
                await _keep(session, asker, text, answer)
    return answer
