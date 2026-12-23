"""What the assistant remembers of a chat: its stored lines, and the same lines as the model reads them."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AssistantMessage
from app.services.assistant_actions import Asker, current_cards
from app.services.assistant_cards import Card, CardKind, dump_cards, load_cards
from app.services.assistant_privacy import LINK_MARK, without_secrets
from app.services.assistant_providers import Turn
from app.services.command_data_search import is_subscription_link

SHOWN_MESSAGES = 30
KEEP_DAYS = 30


@dataclass(frozen=True, slots=True)
class ChatLine:
    is_answer: bool
    text: str
    cards: tuple[Card, ...]


def _mine(asker: Asker, chat_key: str) -> tuple:
    shop_id = asker.scope.shop_id
    return (
        AssistantMessage.actor_key == asker.actor_key,
        AssistantMessage.chat_key == chat_key,
        AssistantMessage.shop_id.is_(None) if shop_id is None else AssistantMessage.shop_id == int(shop_id),
    )


async def load_chat(session: AsyncSession, asker: Asker, chat_key: str, *, limit: int = SHOWN_MESSAGES) -> list[ChatLine]:
    """The last lines of one of this person's chats, oldest first; prepared changes show their present state."""
    rows = list(await session.scalars(
        select(AssistantMessage).where(*_mine(asker, chat_key)).order_by(AssistantMessage.id.desc()).limit(limit)
    ))
    lines = [ChatLine(bool(row.is_answer), row.body, load_cards(row.cards)) for row in reversed(rows)]
    fresh = iter(await current_cards(session, asker, [card for line in lines for card in line.cards]))
    return [replace(line, cards=tuple(next(fresh) for _card in line.cards)) for line in lines]


async def last_chat_key(session: AsyncSession, asker: Asker) -> str:
    key = await session.scalar(
        select(AssistantMessage.chat_key).where(AssistantMessage.actor_key == asker.actor_key)
        .order_by(AssistantMessage.id.desc()).limit(1)
    )
    return str(key or "")


async def keep_lines(
    session: AsyncSession, asker: Asker, chat_key: str, *, question: str, answer: str, cards: Sequence[Card]
) -> None:
    """Store both lines and drop lines past ``KEEP_DAYS``; a subscription link is stored as a mark only."""
    shown = LINK_MARK if is_subscription_link(question) else question
    common = {"shop_id": asker.scope.shop_id, "actor_key": asker.actor_key, "chat_key": chat_key}
    session.add(AssistantMessage(**common, is_answer=False, body=shown))
    await session.flush()
    session.add(AssistantMessage(**common, is_answer=True, body=answer, cards=dump_cards(cards)))
    old = datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)
    await session.execute(delete(AssistantMessage).where(AssistantMessage.created_at < old))
    await session.commit()


def _listed(card: Card) -> str:
    if card.kind is CardKind.ACTION:
        return f"prepared change: {card.title}: {card.subtitle} (state: {card.badge})"
    return f"{card.title} ({card.kind} {card.entity_id})" if card.entity_id else ""


def as_turns(lines: Sequence[ChatLine]) -> list[Turn]:
    """Earlier lines as text; what an answer listed is added so «دومی» or «همین» can be understood."""
    turns = []
    for line in lines:
        text = without_secrets(line.text)
        if not line.is_answer:
            turns.append(Turn(user_text=text))
            continue
        listed = "; ".join(filter(None, map(_listed, line.cards)))
        turns.append(Turn(answer_text=without_secrets(f"{text}\n[{listed}]" if listed else text)))
    return turns
