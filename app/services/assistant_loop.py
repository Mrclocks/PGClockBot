"""The short loop of model steps and tools behind one answer, and the ways it ends early.

One provider connection serves the whole question and the calls of one step run side by side. When the model
says the results are the answer, or it prepared a change, the loop ends without another step. A model that
only announces work («الان بررسی می‌کنم») is told once to do it. When the main model fails, the question
starts again on the backup: tools only read or prepare, so repeating them is harmless.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.assistant_actions import Asker
from app.services.assistant_cards import Card, CardKind, unique_cards
from app.services.assistant_prompt import SYSTEM_PROMPT
from app.services.assistant_providers import (
    Completion, ModelTarget, ProviderError, ProviderFault, Turn, complete, provider_connection,
)
from app.services.assistant_tools import CHANGE_READY, CHANGES_READY, TOOL_SPECS, Outcome, run_call
from app.services.url_safety import UnsafeUrlError

ANSWER_MAX = 3000
ROUNDS_MAX = 6
CALLS_PER_ROUND = 8
NO_ANSWER = "به نتیجه نرسیدم؛ لطفاً دقیق‌تر بنویسید."
FOUND_ONE = "پیدا شد:"
# Said to the model after a step that promised work and did none.
DO_IT_NOW = "[یادآوری سیستم: کاری انجام نشد. همین حالا ابزار مناسب را صدا بزن یا جواب نهایی را بنویس؛ قول کار بعدی نده.]"
_PROMISE_RE = re.compile(r"(?:می[\s\u200c]*(?:کنم|کنیم|گیرم|آورم|آرم|دم|دهم|رم|روم|زنم|گردم|بینم)|خواهم|لحظه|صبر کن)")


@dataclass(slots=True)
class Spent:
    tokens: int = 0
    requests: int = 0


@dataclass(frozen=True, slots=True)
class LoopAnswer:
    text: str
    cards: tuple[Card, ...]
    # Why the main model did not answer, when the backup did.
    main_problem: str = ""


def only_promises(text: str) -> bool:
    """True for no text at all, or a sentence that announces work instead of answering or asking."""
    clean = text.strip()
    return not clean or (not clean.endswith(("؟", "?")) and bool(_PROMISE_RE.search(clean)))


def _finished(outcomes: list[Outcome]) -> str:
    """The ready answer of a step whose every call needs nothing more; empty when the model must go on."""
    if not all(outcome.sentence for outcome in outcomes):
        return ""
    changes = sum(outcome.is_change for outcome in outcomes)
    lines = [outcome.sentence for outcome in outcomes if not outcome.is_change]
    if changes:
        lines.append(CHANGE_READY if changes == 1 else CHANGES_READY)
    return "\n".join(dict.fromkeys(lines))[:ANSWER_MAX]


class _Shown:
    """The last cards the model looked at, and every change it prepared on the way."""

    def __init__(self) -> None:
        self._found: tuple[Card, ...] = ()
        self._changes: tuple[Card, ...] = ()

    def add(self, cards: Iterable[Card]) -> None:
        new = tuple(cards)
        self._changes += tuple(card for card in new if card.kind is CardKind.ACTION)
        self._found = tuple(card for card in new if card.kind is not CardKind.ACTION) or self._found

    @property
    def cards(self) -> tuple[Card, ...]:
        # A prepared change is the answer; the rows looked up on the way to it would only hide it.
        return unique_cards(self._changes or self._found)


async def _run_model(
    sessions: async_sessionmaker[AsyncSession], target: ModelTarget, asker: Asker, turns: list[Turn], spent: Spent
) -> tuple[str, tuple[Card, ...]]:
    steps, shown, reminded, worked = list(turns), _Shown(), False, False
    for _round in range(ROUNDS_MAX):
        step: Completion = await complete(target, SYSTEM_PROMPT, steps, TOOL_SPECS)
        spent.tokens += step.tokens
        spent.requests += 1
        if not step.calls:
            if worked or reminded or not only_promises(step.text):
                return step.text[:ANSWER_MAX], shown.cards
            reminded = True
            steps += [*([Turn(raw=step.raw)] if step.text else []), Turn(user_text=DO_IT_NOW)]
            continue
        if len(step.calls) > CALLS_PER_ROUND:
            raise ProviderError(ProviderFault.ANSWER)
        worked = True
        outcomes = list(await asyncio.gather(*(run_call(sessions, asker, call) for call in step.calls)))
        shown.add(card for outcome in outcomes for card in outcome.cards)
        ready = _finished(outcomes)
        if ready:
            return ready, shown.cards
        steps += [Turn(raw=step.raw), Turn(results=tuple(outcome.result for outcome in outcomes))]
    return NO_ANSWER, shown.cards


async def ask_models(
    sessions: async_sessionmaker[AsyncSession], targets: list[ModelTarget], asker: Asker, turns: list[Turn], spent: Spent
) -> LoopAnswer:
    """The first model that answers; raises ``ProviderError`` of the first one when none does."""
    problem: Exception | None = None
    async with provider_connection():
        for target in targets:
            try:
                text, cards = await _run_model(sessions, target, asker, turns, spent)
            except (ProviderError, UnsafeUrlError) as exc:
                problem = problem or exc
                continue
            if text or cards:
                return LoopAnswer(text or FOUND_ONE, cards, str(problem or ""))
    raise problem or ProviderError(ProviderFault.ANSWER)
