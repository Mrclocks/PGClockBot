"""The closed list of things a model may ask for, and the check of what it asked.

A model only names a tool from ``TOOLS`` and fills its fields; unknown names, unknown fields and
out-of-range values are refused with a message the model can correct itself from. All tools only read.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services import assistant_queries as queries
from app.services.assistant_cards import Card
from app.services.assistant_privacy import payload_without_secrets
from app.services.assistant_providers import ToolCall, ToolResult, ToolSpec
from app.services.users_ops import DEFAULT_EXPIRE_DAYS

logger = logging.getLogger(__name__)

QUERY_MAX = 64
ROW_ID_MAX = 2**31 - 1
DAYS_MAX = 60
TOOL_FAILED = "این اطلاعات الان خوانده نشد."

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
        if not isinstance(value, str) or (self.choices and value not in self.choices):
            raise ValueError(f"{name}: allowed values: {', '.join(self.choices) or 'text'}")
        return value.strip()[:QUERY_MAX]


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    about: str
    fields: dict[str, Field]
    run: queries.Runner

    def spec(self) -> ToolSpec:
        required = [name for name, field in self.fields.items() if field.required]
        properties = {name: field.schema() for name, field in self.fields.items()}
        return ToolSpec(self.name, self.about, {
            "type": "object", "properties": properties, "required": required, "additionalProperties": False,
        })

    def read(self, raw: dict[str, object] | None) -> dict[str, str | int]:
        if raw is None:
            raise ValueError("arguments must be a JSON object")
        unknown = set(raw) - set(self.fields)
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
        "Find where something is in the panel: a page, menu or setting. Use for «where is», «how do I change» "
        "and for any request to change something, because you cannot change anything yourself.",
        {"query": Field("One or two Persian words naming the page or setting", "", required=True)},
        queries.find_places,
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


def _result(call: ToolCall, data: dict[str, object], *, is_error: bool = False) -> ToolResult:
    content = json.dumps(payload_without_secrets(data), ensure_ascii=False)
    return ToolResult(call.call_id, content, is_error)


async def run_call(
    sessions: async_sessionmaker[AsyncSession], scope: queries.ToolScope, call: ToolCall
) -> tuple[ToolResult, tuple[Card, ...]]:
    """Run one call in its own short session; a refused or failed call answers the model, never raises."""
    try:
        tool, arguments = read_call(call)
        async with sessions() as session:
            found = await tool.run(session, scope, **arguments)
    except ValueError as exc:
        return _result(call, {"error": str(exc)}, is_error=True), ()
    except SQLAlchemyError:
        logger.warning("assistant tool %s failed", call.name[:40], exc_info=True)
        return _result(call, {"error": TOOL_FAILED}, is_error=True), ()
    return _result(call, found.data), found.cards
