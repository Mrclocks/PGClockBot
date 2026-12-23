"""The test a model must pass before it may answer: real Persian requests against the real tools list.

No tool is run and no shop data is sent. A case passes when the model picks the expected tool with the
expected values; the unclear ones pass when it asks instead of guessing.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import py_compat
from app.services import assistant_models
from app.services.assistant_prompt import SYSTEM_PROMPT
from app.services.assistant_providers import (
    Completion, ModelTarget, ProviderError, ProviderFault, Turn, claude_format_targets, complete, provider_connection,
)
from app.services.assistant_tools import TOOL_SPECS, read_call
from app.services.assistant_usage import add_usage
from app.services.list_query import fold_search_text
from app.services.numbers import to_fa_digits
from app.services.url_safety import UnsafeUrlError

PARALLEL_REQUESTS = 4
# Shorter than the usual 60 seconds after which a web server in front of the panel gives up.
TEST_SECONDS = 50
CHOICE_PASS = 9
ASK_PASS = 1
# Faults of the account or the connection, which say nothing about how well the model understands.
OUTSIDE_FAULTS = frozenset({ProviderFault.KEY, ProviderFault.BILLING, ProviderFault.BUSY, ProviderFault.UNREACHABLE})


@dataclass(frozen=True, slots=True)
class ModelCase:
    text: str
    # Accepted tools; empty means the model must ask a question instead.
    tools: tuple[str, ...]
    values: dict[str, str | int] = field(default_factory=dict)


CASES: tuple[ModelCase, ...] = (
    ModelCase("علی رضایی رو پیدا کن", ("find_customers",), {"query": "علی رضایی"}),
    ModelCase("کدوم سرویس‌ها تا ۵ روز دیگه تموم میشن؟", ("find_services",), {"state": "expiring", "days": 5}),
    ModelCase("امروز چقدر فروختیم؟", ("sales_report",), {"period": "day"}),
    ModelCase("رسیدهای منتظر تایید رو نشون بده", ("find_payments",), {"status": "pending"}),
    ModelCase("تیکت‌هایی که هنوز جواب ندادیم", ("find_tickets",), {"status": "waiting"}),
    ModelCase("دیروز چند تا سفارش تحویل شد؟", ("find_orders",), {"status": "delivered", "period": "yesterday"}),
    ModelCase("کیا مسدود شدن؟", ("find_customers",), {"state": "blocked"}),
    ModelCase("کیا حجمشون داره تموم میشه؟", ("find_services",), {"state": "volume_low"}),
    ModelCase("لیست پلن‌ها رو بیار", ("find_plans",)),
    ModelCase("تنظیمات کارت بانکی کجاست؟", ("find_places", "find_settings")),
)
UNCLEAR_CASES: tuple[ModelCase, ...] = (
    ModelCase("حسابش رو نشون بده", ()),
    ModelCase("اون یکی چی شد؟", ()),
)


@dataclass(frozen=True, slots=True)
class CaseResult:
    right_tool: bool
    right_values: bool
    tokens: int


@dataclass(frozen=True, slots=True)
class ModelReport:
    understood: int
    chosen: int
    asked: int
    tokens: int
    requests: int
    # Why some requests got no answer, when that was not the model's own doing.
    outside_fault: ProviderFault | None = None

    @property
    def passed(self) -> bool:
        return self.understood >= CHOICE_PASS and self.chosen >= CHOICE_PASS and self.asked >= ASK_PASS

    @property
    def rows(self) -> tuple[tuple[str, str, bool], ...]:
        """Label, result and whether that part passed, for the settings page and the bot."""
        total = to_fa_digits(len(CASES))
        unclear = to_fa_digits(len(UNCLEAR_CASES))
        return (
            ("فهم فارسی", f"{to_fa_digits(self.understood)} از {total}", self.understood >= CHOICE_PASS),
            ("انتخاب کار درست", f"{to_fa_digits(self.chosen)} از {total}", self.chosen >= CHOICE_PASS),
            ("پرسیدن وقتی مبهم است", f"{to_fa_digits(self.asked)} از {unclear}", self.asked >= ASK_PASS),
        )

    @property
    def summary(self) -> str:
        return "، ".join(f"{label}: {result}" for label, result, _ok in self.rows)


def _same(expected: str | int, given: str | int | None) -> bool:
    return fold_search_text(str(expected)) == fold_search_text(str(given))


def judge(case: ModelCase, step: Completion) -> CaseResult:
    if not case.tools:
        asked = not step.calls and bool(step.text)
        return CaseResult(asked, asked, step.tokens)
    for call in step.calls:
        try:
            tool, values = read_call(call)
        except ValueError:
            continue
        if tool.name in case.tools:
            matches = all(_same(value, values.get(name)) for name, value in case.values.items())
            return CaseResult(True, matches, step.tokens)
    return CaseResult(False, False, step.tokens)


async def _run_case(target: ModelTarget, case: ModelCase, slots: asyncio.Semaphore) -> CaseResult:
    async with slots:
        return judge(case, await complete(target, SYSTEM_PROMPT, [Turn(user_text=case.text)], TOOL_SPECS))


async def run_test(target: ModelTarget) -> ModelReport:
    """Run every case; raises ``ProviderError`` when the key, the model or the connection does not work.

    The first case runs alone, so a wrong key costs one request and not twelve.
    """
    slots = asyncio.Semaphore(PARALLEL_REQUESTS)
    cases = (*CASES, *UNCLEAR_CASES)
    first = await _run_case(target, cases[0], slots)
    rest = await asyncio.gather(*(_run_case(target, case, slots) for case in cases[1:]), return_exceptions=True)
    results, outside_fault = [first], None
    for result in rest:
        if isinstance(result, ProviderError):
            # A case without an answer counts as failed; the others still tell how the model does.
            if result.fault in OUTSIDE_FAULTS:
                outside_fault = result.fault
            result = CaseResult(False, False, 0)
        elif isinstance(result, BaseException):
            raise result
        results.append(result)
    choice, unclear = results[: len(CASES)], results[len(CASES):]
    return ModelReport(
        understood=sum(r.right_values for r in choice), chosen=sum(r.right_tool for r in choice),
        asked=sum(r.right_tool for r in unclear), tokens=sum(r.tokens for r in results), requests=len(results),
        outside_fault=outside_fault,
    )


async def _better_format(target: ModelTarget) -> tuple[ModelTarget, int, int]:
    """The service's own Claude format when it answers one case right, else ``target``; with the requests and tokens used."""
    tokens = requests = 0
    for candidate in claude_format_targets(target):
        requests += 1
        try:
            result = await _run_case(candidate, CASES[0], asyncio.Semaphore(1))
        except (ProviderError, UnsafeUrlError):
            continue
        tokens += result.tokens
        if result.right_tool:
            return candidate, requests, tokens
    return target, requests, tokens


async def _test_best_format(target: ModelTarget) -> tuple[ModelTarget, ModelReport]:
    async with provider_connection():
        best, requests, tokens = await _better_format(target)
        report = await run_test(best)
    return best, replace(report, requests=report.requests + requests, tokens=report.tokens + tokens)


async def _checked(
    sessions: async_sessionmaker[AsyncSession], target: ModelTarget, shop_id: int | None
) -> tuple[ModelTarget, ModelReport]:
    """Test ``target`` with no database session open, then count what the test used.

    A test that fell short because the provider was busy or out of reach is an error and not a verdict:
    a working model must not lose its role to a crowded minute.
    """
    try:
        async with py_compat.timeout(TEST_SECONDS):
            best, report = await _test_best_format(target)
    except (TimeoutError, asyncio.TimeoutError):
        raise ProviderError(ProviderFault.UNREACHABLE) from None
    async with sessions() as session:
        await add_usage(session, shop_id=shop_id, tokens=report.tokens, requests=report.requests)
    if not report.passed and report.outside_fault is not None:
        raise ProviderError(report.outside_fault)
    return best, report


async def connect_model(
    sessions: async_sessionmaker[AsyncSession], target: ModelTarget, *, shop_id: int | None
) -> tuple[assistant_models.ModelRow, ModelReport]:
    """Test a new model and save it; one that fails the test is saved without a role."""
    target, report = await _checked(sessions, target, shop_id)
    async with sessions() as session:
        row = await assistant_models.add_model(
            session, target, shop_id=shop_id, tools_ok=report.passed, report=report.summary
        )
    return row, report


async def retest_model(
    sessions: async_sessionmaker[AsyncSession], model_id: int, *, shop_id: int | None
) -> ModelReport:
    async with sessions() as session:
        target = await assistant_models.load_target(session, model_id, shop_id=shop_id)
    target, report = await _checked(sessions, target, shop_id)
    async with sessions() as session:
        await assistant_models.save_test(
            session, model_id, target, shop_id=shop_id, tools_ok=report.passed, report=report.summary
        )
    return report
