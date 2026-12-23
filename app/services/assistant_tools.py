"""The closed list of things a model may ask for, and the check of what it asked.

A model only names a tool from ``TOOLS`` and fills its fields; unknown names, unknown fields and
out-of-range values are refused with a message the model can correct itself from. A tool either reads, or
prepares a change that waits for the person's own tap; none of them changes anything.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services import assistant_catalog_queries as catalog, assistant_changes as changes, assistant_queries as queries
from app.services.assistant_actions import Asker, save_change
from app.services.assistant_cards import Card
from app.services.assistant_privacy import payload_without_secrets
from app.services.assistant_providers import ToolCall, ToolResult, ToolSpec
from app.services.assistant_sentences import is_empty, sentence_of
from app.services.bot_user_admin import MAX_ADMIN_WALLET_CREDIT, MAX_EXTEND_DAYS, MAX_EXTEND_GB
from app.services.users_ops import DEFAULT_EXPIRE_DAYS

logger = logging.getLogger(__name__)

QUERY_MAX = 64
ROW_ID_MAX = 2**31 - 1
DAYS_MAX = 60
PLAN_NAME_MAX = 128
REASON_MAX = 200
TOOL_FAILED = "این اطلاعات الان خوانده نشد."
# Whether the result itself is the answer; asked of the model so a plain request ends one step earlier.
FINISH = "finish"
FINISH_ABOUT = (
    "true when showing these results fully answers the person, so no further step or comment is needed: lists, counts, "
    "reports and lookups. false when you must look at the result first."
)
CHANGE_READY = "آماده شد؛ فقط با «تأیید» شما انجام می‌شود."
CHANGES_READY = "این تغییرها آماده شد؛ هر کدام فقط با «تأیید» خودش انجام می‌شود."

PERIODS = ("any", "today", "yesterday", "week", "month")
ORDER_STATUSES = (
    "any", "pending", "awaiting_receipt", "awaiting_approval", "paid", "delivering", "delivered", "rejected", "cancelled",
)


@dataclass(frozen=True, slots=True)
class Field:
    """One argument: a short text, a whole number up to ``maximum``, or one of ``choices``."""

    about: str
    default: str | int
    choices: tuple[str, ...] = ()
    maximum: int = 0
    required: bool = False
    longest: int = QUERY_MAX

    def schema(self) -> dict[str, object]:
        if self.choices:
            return {"type": "string", "enum": list(self.choices), "description": self.about}
        return {"type": "integer" if self.maximum else "string", "description": self.about}

    def read(self, name: str, value: object) -> str | int:
        if self.maximum:
            # A model may write a whole number as text; anything else is refused.
            number = int(value) if isinstance(value, str) and value.isascii() and value.isdigit() else value
            if type(number) is not int or not 0 < number <= self.maximum:
                raise ValueError(f"{name}: a whole number from 1 to {self.maximum} is needed")
            return number
        if type(value) is int and not self.choices:
            value = str(value)
        if not isinstance(value, str) or (self.choices and value not in self.choices):
            raise ValueError(f"{name}: allowed values: {', '.join(self.choices) or 'text'}")
        return value.strip()[: self.longest]


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    about: str
    fields: dict[str, Field]
    # Exactly one of the two: a search, or a change described for the person to confirm.
    run: queries.Runner | None = None
    prepare: Callable[..., Awaitable[changes.Change]] | None = None

    def spec(self) -> ToolSpec:
        required = [name for name, field in self.fields.items() if field.required]
        properties = {name: field.schema() for name, field in self.fields.items()}
        if self.run:
            properties[FINISH] = {"type": "boolean", "description": FINISH_ABOUT}
        return ToolSpec(self.name, self.about, {
            "type": "object", "properties": properties, "required": required, "additionalProperties": False,
        })

    def read(self, raw: dict[str, object] | None) -> dict[str, str | int]:
        if raw is None:
            raise ValueError("arguments must be a JSON object")
        unknown = set(raw) - set(self.fields) - {FINISH}
        if unknown:
            raise ValueError(f"unknown fields; allowed: {', '.join(self.fields)}")
        values: dict[str, str | int] = {}
        for name, field in self.fields.items():
            given = raw.get(name)
            if given in (None, "") or (given == 0 and field.maximum):
                if field.required:
                    raise ValueError(f"{name} is required")
                values[name] = field.default
            else:
                values[name] = field.read(name, given)
        return values


_CUSTOMER_ID = Field("customer_id from an earlier result; never a guess", 0, maximum=ROW_ID_MAX)
_SERVICE_ID = Field("service_id from an earlier result; never a guess", 0, maximum=ROW_ID_MAX, required=True)
_REASON = Field("Why, in the person's own words, if they said; the customer reads it", "", longest=REASON_MAX)
_PERIOD = Field("Time range of the rows", "any", PERIODS)

TOOLS: tuple[Tool, ...] = (
    Tool(
        "find_customers",
        "Search customers by name, @username, numeric id or service name, or list the blocked ones or those without a "
        "service. Returns the total and the newest few.",
        {
            "query": Field("Part of the name, username, id or service name, as the person wrote it", ""),
            "state": Field("Which customers", "any", ("any", "blocked", "no_service")),
        },
        queries.find_customers,
    ),
    Tool(
        "customer_details",
        "One customer's wallet, services with remaining days and volume, and last orders. Needs a customer_id.",
        {"customer_id": Field(_CUSTOMER_ID.about, 0, maximum=ROW_ID_MAX, required=True)},
        queries.customer_details,
    ),
    Tool(
        "find_services",
        "Search or count services (subscriptions) by state: about to expire, expired, low or finished volume, disabled. "
        "Returns the total and a few rows with their customers.",
        {
            "query": Field("Part of the service name or its customer's name; empty for all", ""),
            "state": Field("Which services", "any", (
                "any", "active", "expiring", "expired", "volume_low", "volume_finished", "disabled",
            )),
            "days": Field("For state=expiring: ends within this many days", DEFAULT_EXPIRE_DAYS, maximum=DAYS_MAX),
        },
        queries.find_services,
    ),
    Tool(
        "find_orders",
        "Search, count or sum orders. awaiting_approval = waiting for staff approval; delivered = successful sale. "
        "Yesterday's sales are status=delivered with period=yesterday.",
        {
            "customer_id": _CUSTOMER_ID,
            "order_id": Field("The order number the person named", 0, maximum=ROW_ID_MAX),
            "status": Field("Order status", "any", ORDER_STATUSES),
            "period": _PERIOD,
        },
        queries.find_orders,
    ),
    Tool(
        "find_payments",
        "Search, count or sum payments and wallet top-ups. status=pending lists the receipts waiting for review.",
        {
            "customer_id": _CUSTOMER_ID,
            "status": Field("Payment status", "any", ("any", "pending", "approved", "rejected", "voided")),
            "period": _PERIOD,
        },
        queries.find_payments,
    ),
    Tool(
        "find_tickets",
        "Search or count support tickets. waiting = customer has no answer yet.",
        {
            "customer_id": _CUSTOMER_ID,
            "status": Field("Ticket status", "any", ("any", "waiting", "answered", "closed")),
            "query": Field("Part of the ticket's subject", ""),
        },
        queries.find_tickets,
    ),
    Tool(
        "sales_report",
        "Revenue, number of sales, new customers and open work of the shop for today, 7 days or 30 days.",
        {"period": Field("Report range", "day", ("day", "week", "month"), required=True)},
        queries.sales_report,
    ),
    Tool(
        "find_places",
        "Find where something is in the panel: a page, menu or setting. Use for «where is», «how do I» and for "
        "anything no other tool can do.",
        {"query": Field("One or two Persian words naming the page or setting", "", required=True)},
        queries.find_places,
    ),
    Tool(
        "find_plans",
        "The shop's sale plans (tariffs): name, price, duration, volume, category, on sale or not. Empty query for all.",
        {
            "query": Field("Part of the plan's name; empty for all", ""),
            "state": Field("Which plans", "any", ("any", "active", "inactive")),
        },
        catalog.find_plans,
    ),
    Tool(
        "find_settings",
        "Read the bot's settings: payment methods, limits, trial account, referral, reminders, reports, backup, tickets "
        "and so on. Gives each setting's key, current value and allowed values. With an empty query and state on or off "
        "it lists every switch in that state.",
        {
            "query": Field("One to three Persian words of the setting's name, such as «کارت به کارت»", ""),
            "state": Field("Only with an empty query", "any", ("any", "on", "off")),
        },
        catalog.find_settings,
    ),
    Tool(
        "panel_status",
        "PasarGuard itself: how many VPN users it has (total, online, active, expired, finished, disabled) and whether "
        "its nodes (servers) are connected.",
        {},
        catalog.panel_status,
    ),
    Tool(
        "find_resellers",
        "The representatives (نماینده) and how many customers each has.",
        {"query": Field("Part of the name or @username; empty for all", "")},
        catalog.find_resellers,
    ),
    Tool(
        "top_sellers",
        "Best-selling plans or best customers of a period, by money.",
        {"by": Field("What to rank", "plan", ("plan", "customer"), required=True), "period": _PERIOD},
        catalog.top_sellers,
    ),
    Tool(
        "change_setting",
        "Prepare a change of one setting. The key comes from find_settings.",
        {
            "setting": Field("The setting's key from find_settings", "", required=True),
            "value": Field("on, off, a whole number or one of the allowed values", "", required=True),
        },
        prepare=changes.prepare_setting,
    ),
    Tool(
        "change_plan",
        "Prepare a change of one plan's price, name, duration, volume or sale state. Call once per plan and field.",
        {
            "plan_id": Field("plan_id from find_plans; never a guess", 0, maximum=ROW_ID_MAX, required=True),
            "field": Field("What to change", "", tuple(changes.PLAN_FIELDS), required=True),
            "value": Field(
                "price: whole toman, such as 200000; days and gb: a number, 0 for unlimited; active: on or off; name: the text",
                "", required=True, longest=PLAN_NAME_MAX,
            ),
        },
        prepare=changes.prepare_plan,
    ),
    Tool(
        "change_service_quota",
        "Prepare adding days or volume to one service, or taking some away.",
        {
            "service_id": _SERVICE_ID,
            "direction": Field("add or reduce", "", ("add", "reduce"), required=True),
            "days": Field("Days to add or reduce", 0, maximum=MAX_EXTEND_DAYS),
            "gb": Field("Gigabytes to add or reduce", 0, maximum=MAX_EXTEND_GB),
            "reason": _REASON,
        },
        prepare=changes.prepare_quota,
    ),
    Tool(
        "change_service_state",
        "Prepare turning one service off (its remaining time is kept) or on again.",
        {
            "service_id": _SERVICE_ID, "state": Field("off or on", "", ("off", "on"), required=True), "reason": _REASON,
        },
        prepare=changes.prepare_service,
    ),
    Tool(
        "change_wallet",
        "Prepare adding money to a customer's wallet or taking money out of it.",
        {
            "customer_id": Field(_CUSTOMER_ID.about, 0, maximum=ROW_ID_MAX, required=True),
            "direction": Field("credit adds, debit takes", "", ("credit", "debit"), required=True),
            "amount": Field("Whole toman, such as 50000", 0, maximum=MAX_ADMIN_WALLET_CREDIT, required=True),
            "reason": _REASON,
        },
        prepare=changes.prepare_wallet,
    ),
    Tool(
        "change_customer_block",
        "Prepare blocking a customer from the bot, or unblocking.",
        {
            "customer_id": Field(_CUSTOMER_ID.about, 0, maximum=ROW_ID_MAX, required=True),
            "state": Field("What the customer becomes", "", ("blocked", "unblocked"), required=True),
            "reason": _REASON,
        },
        prepare=changes.prepare_block,
    ),
)
TOOL_SPECS: tuple[ToolSpec, ...] = tuple(tool.spec() for tool in TOOLS)
_TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}


def read_call(call: ToolCall) -> tuple[Tool, dict[str, str | int]]:
    """The tool and its checked arguments; raises ``ValueError`` for anything outside the list."""
    tool = _TOOLS_BY_NAME.get(call.name)
    if tool is None:
        raise ValueError(f"unknown tool; allowed: {', '.join(_TOOLS_BY_NAME)}")
    return tool, tool.read(call.arguments)


@dataclass(frozen=True, slots=True)
class Outcome:
    """What one call gave: the model's copy, the person's cards, and a ready sentence when nothing more is needed."""

    result: ToolResult
    cards: tuple[Card, ...] = ()
    sentence: str = ""
    is_change: bool = False


def _result(call: ToolCall, data: dict[str, object], *, is_error: bool = False) -> ToolResult:
    content = json.dumps(payload_without_secrets(data), ensure_ascii=False)
    return ToolResult(call.call_id, content, is_error)


async def _prepare(
    sessions: async_sessionmaker[AsyncSession], asker: Asker, call: ToolCall, tool: Tool, arguments: dict[str, str | int]
) -> Outcome:
    async with sessions() as session:
        change = await tool.prepare(session, asker.scope, **arguments)
    async with sessions() as session:
        card = await save_change(session, asker, change)
    data = {"prepared": change.title, "details": change.details, "state": "waiting for the person's own tap; not done yet"}
    return Outcome(_result(call, data), (card,), CHANGE_READY, is_change=True)


async def run_call(sessions: async_sessionmaker[AsyncSession], asker: Asker, call: ToolCall) -> Outcome:
    """Run one call in its own short session; a refused or failed call answers the model, never raises."""
    try:
        tool, arguments = read_call(call)
        if tool.prepare:
            return await _prepare(sessions, asker, call, tool, arguments)
        async with sessions() as session:
            found = await tool.run(session, asker.scope, **arguments)
    except ValueError as exc:
        return Outcome(_result(call, {"error": str(exc)}, is_error=True))
    except SQLAlchemyError:
        logger.warning("assistant tool %s failed", call.name[:40], exc_info=True)
        return Outcome(_result(call, {"error": TOOL_FAILED}, is_error=True))
    is_final = (call.arguments or {}).get(FINISH) is True and not is_empty(found.data)
    return Outcome(_result(call, found.data), found.cards, sentence_of(tool.name, found.data, arguments) if is_final else "")


async def run_directly(
    sessions: async_sessionmaker[AsyncSession], asker: Asker, name: str, arguments: dict[str, str | int]
) -> tuple[str, tuple[Card, ...]]:
    """One search without a model: its ready sentence and cards; raises ``ValueError`` with a safe message."""
    tool = _TOOLS_BY_NAME[name]
    values = tool.read(dict(arguments))
    async with sessions() as session:
        found = await tool.run(session, asker.scope, **values)
    return sentence_of(name, found.data, values), found.cards
