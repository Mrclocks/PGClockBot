"""AI providers the assistant can talk to, behind one small request and answer shape.

Two wire formats cover every service: Anthropic's Messages API, and the ``/chat/completions`` format
that GPT, Gemini, DeepSeek, OpenRouter and most other services accept. A client lives for one question
(``provider_connection``) or one request, follows the «دستیار هوشمند» proxy route and never follows
redirects, so a key is only sent to the address it was saved for. Provider error text is logged by type,
never shown.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace

import httpx

from app.py_compat import StrEnum
from app.services.outbound_proxy import ProxyRoute, route_http_client
from app.services.redact import redact
from app.services.url_safety import ensure_host_resolves_public, validate_public_https_url

logger = logging.getLogger(__name__)

ANTHROPIC_VERSION = "2026-10-21"
CUSTOM = "custom"
# The same kind of service, answering in Claude's own format; chosen by the test, never by the person.
CUSTOM_CLAUDE = "custom-claude"
MAX_ANSWER_TOKENS = 8000
RESPONSE_BYTES_MAX = 2_000_000
MODEL_LIST_LIMIT = 200
API_KEY_MAX = 512
MODEL_NAME_MAX = 128
BASE_URL_MAX = 255
SERVER_ERRORS_FROM = 500
# Half of an answer's whole time, so a silent main model leaves the backup its turn.
_TIMEOUT = httpx.Timeout(27, connect=10)


class WireFormat(StrEnum):
    ANTHROPIC = "anthropic"
    OPENAI = "openai"


@dataclass(frozen=True, slots=True)
class ProviderPreset:
    key: str
    label: str
    base_url: str
    wire: WireFormat = WireFormat.OPENAI
    # The newer GPT models refuse ``max_tokens``; the other services know only that name.
    limit_field: str = "max_tokens"
    # The person gave the address themselves.
    is_custom: bool = False


PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset("claude", "Claude", "https://api.anthropic.com/v1", WireFormat.ANTHROPIC),
    ProviderPreset("gpt", "GPT", "https://api.openai.com/v1", limit_field="max_completion_tokens"),
    ProviderPreset("gemini", "Gemini", "https://generativelanguage.googleapis.com/v1beta/openai"),
    ProviderPreset("deepseek", "DeepSeek", "https://api.deepseek.com/v1"),
    ProviderPreset("openrouter", "OpenRouter", "https://openrouter.ai/api/v1"),
    ProviderPreset(CUSTOM, "سرویس دیگر", "", is_custom=True),
)
_CUSTOM_CLAUDE = ProviderPreset(CUSTOM_CLAUDE, "سرویس دیگر", "", WireFormat.ANTHROPIC, is_custom=True)
_PRESETS_BY_KEY = {preset.key: preset for preset in (*PRESETS, _CUSTOM_CLAUDE)}


class ProviderFault(StrEnum):
    KEY = "key"
    BILLING = "billing"
    MODEL = "model"
    BUSY = "busy"
    REQUEST = "request"
    UNREACHABLE = "unreachable"
    REFUSED = "refused"
    ANSWER = "answer"


FAULT_TEXTS: dict[ProviderFault, str] = {
    ProviderFault.KEY: "کلید API پذیرفته نشد؛ کلید را بررسی کنید.",
    ProviderFault.BILLING: "اعتبار حساب شما نزد سرویس‌دهنده تمام شده است.",
    ProviderFault.MODEL: "این مدل پیدا نشد یا حساب شما به آن دسترسی ندارد.",
    ProviderFault.BUSY: "سرویس‌دهنده فعلاً شلوغ است یا سقف درخواست حساب شما پر شده؛ کمی بعد دوباره امتحان کنید.",
    ProviderFault.REQUEST: "سرویس‌دهنده این درخواست را نپذیرفت؛ کلید و نام مدل را بررسی کنید. شاید هم این مدل ابزار را پشتیبانی نمی‌کند.",
    ProviderFault.UNREACHABLE: "سرور به سرویس‌دهنده وصل نشد؛ اگر دسترسی مستقیم ندارد از «پروکسی خروجی» برایش پروکسی بگذارید.",
    ProviderFault.REFUSED: "مدل به این درخواست جواب نداد.",
    ProviderFault.ANSWER: "جواب سرویس‌دهنده قابل خواندن نبود.",
}
_STATUS_FAULTS: dict[int, ProviderFault] = {
    400: ProviderFault.REQUEST, 401: ProviderFault.KEY, 402: ProviderFault.BILLING, 403: ProviderFault.KEY,
    404: ProviderFault.MODEL, 408: ProviderFault.UNREACHABLE, 422: ProviderFault.REQUEST, 429: ProviderFault.BUSY,
}


class ProviderError(Exception):
    """A request that gave no usable answer; ``str()`` is safe to show."""

    def __init__(self, fault: ProviderFault) -> None:
        super().__init__(FAULT_TEXTS[fault])
        self.fault = fault


@dataclass(frozen=True, slots=True)
class ModelTarget:
    """Where one model answers and the key it needs; never logged."""

    preset: ProviderPreset
    base_url: str
    model_name: str
    api_key: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ToolCall:
    call_id: str
    name: str
    # None when the model wrote arguments that are not a JSON object.
    arguments: dict[str, object] | None


@dataclass(frozen=True, slots=True)
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False


@dataclass(frozen=True, slots=True)
class Turn:
    """One step of a conversation: a person's text, an earlier answer, a raw model step, or tool results."""

    user_text: str = ""
    answer_text: str = ""
    # The provider's own message, sent back untouched while the model is still using tools.
    raw: dict[str, object] | None = None
    results: tuple[ToolResult, ...] = ()


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    calls: tuple[ToolCall, ...]
    tokens: int
    raw: dict[str, object]


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, object]


def preset_of(key: str) -> ProviderPreset:
    preset = _PRESETS_BY_KEY.get(key)
    if preset is None:
        raise ValueError("سرویس‌دهنده معتبر نیست.")
    return preset


def build_target(provider: str, model_name: str, api_key: str, *, custom_url: str = "") -> ModelTarget:
    """A checked target; raises ``ValueError`` with a message for the person who filled the form."""
    preset = preset_of(provider)
    base_url = validate_public_https_url(custom_url)[0].rstrip("/") if preset.is_custom else preset.base_url
    if len(base_url) > BASE_URL_MAX:
        raise ValueError("آدرس سرویس بیش از حد بلند است.")
    key, name = api_key.strip(), model_name.strip()
    if not key or len(key) > API_KEY_MAX or not key.isascii() or not key.isprintable() or " " in key:
        raise ValueError("کلید API معتبر نیست.")
    if len(name) > MODEL_NAME_MAX or not name.isprintable():
        raise ValueError("نام مدل معتبر نیست.")
    return ModelTarget(preset, base_url, name, key)


def claude_format_targets(target: ModelTarget) -> list[ModelTarget]:
    """The same service in Claude's own format, by likely address; empty unless it is a custom Claude model.

    Many resellers of Claude answer both formats, and the own one keeps prompt caching and the model's
    reasoning between steps, so it is faster and more exact.
    """
    if target.preset.key != CUSTOM or "claude" not in target.model_name.lower():
        return []
    base = target.base_url
    bases = [base] if base.endswith("/v1") else [f"{base}/v1", base]
    return [replace(target, preset=_CUSTOM_CLAUDE, base_url=url) for url in bases if len(url) <= BASE_URL_MAX]


def _headers(target: ModelTarget) -> dict[str, str]:
    if target.preset.wire is WireFormat.ANTHROPIC:
        # A reseller may read the key from either header; Anthropic itself takes only its own.
        bearer = {"Authorization": f"Bearer {target.api_key}"} if target.preset.is_custom else {}
        return {"x-api-key": target.api_key, "anthropic-version": ANTHROPIC_VERSION, **bearer}
    return {"Authorization": f"Bearer {target.api_key}"}


async def _read_json(response: httpx.Response) -> dict[str, object]:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > RESPONSE_BYTES_MAX:
            raise ProviderError(ProviderFault.ANSWER)
    try:
        data = json.loads(body)
    except ValueError:
        raise ProviderError(ProviderFault.ANSWER) from None
    if not isinstance(data, dict):
        raise ProviderError(ProviderFault.ANSWER)
    return data


async def _error_type(response: httpx.Response) -> str:
    """The provider's short error type for the log; its message may quote the request and is left out."""
    try:
        error = (await _read_json(response)).get("error")
    except ProviderError:
        return "-"
    return redact(error.get("type") or error.get("code") or "-", limit=60) if isinstance(error, dict) else "-"


def _fault_of(status: int) -> ProviderFault:
    fallback = ProviderFault.BUSY if status >= SERVER_ERRORS_FROM else ProviderFault.UNREACHABLE
    return _STATUS_FAULTS.get(status, fallback)


_open_client: ContextVar[httpx.AsyncClient | None] = ContextVar("assistant_provider_client", default=None)


@asynccontextmanager
async def provider_connection() -> AsyncIterator[None]:
    """Keep one connection for every request made inside, so only the first pays for connecting."""
    async with route_http_client(ProxyRoute.AI, timeout=_TIMEOUT, follow_redirects=False) as client:
        token = _open_client.set(client)
        try:
            yield
        finally:
            _open_client.reset(token)


@asynccontextmanager
async def _client() -> AsyncIterator[httpx.AsyncClient]:
    client = _open_client.get()
    if client is not None:
        yield client
        return
    async with route_http_client(ProxyRoute.AI, timeout=_TIMEOUT, follow_redirects=False) as own:
        yield own


async def _send(target: ModelTarget, method: str, path: str, body: dict[str, object] | None = None) -> dict[str, object]:
    if target.preset.is_custom:
        # Checked before every request: a name may start to point inside the server's network later.
        await ensure_host_resolves_public(httpx.URL(target.base_url).host)
    try:
        async with (
            _client() as client,
            client.stream(method, f"{target.base_url}{path}", headers=_headers(target), json=body) as response,
        ):
            if response.status_code == httpx.codes.OK:
                return await _read_json(response)
            fault = _fault_of(response.status_code)
            logger.warning(
                "assistant provider %s answered %s (%s)",
                target.preset.key, response.status_code, await _error_type(response),
            )
            raise ProviderError(fault)
    except httpx.HTTPError as exc:
        logger.warning("assistant provider %s unreachable: %s", target.preset.key, type(exc).__name__)
        raise ProviderError(ProviderFault.UNREACHABLE) from None


async def list_models(target: ModelTarget) -> list[str]:
    """Model names the key may use, as the provider lists them."""
    path = "/models?limit=100" if target.preset.wire is WireFormat.ANTHROPIC else "/models"
    rows = (await _send(target, "GET", path)).get("data")
    names = [str(row.get("id") or "") for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    clean = [name.removeprefix("models/") for name in names if 0 < len(name) <= MODEL_NAME_MAX]
    return list(dict.fromkeys(clean))[:MODEL_LIST_LIMIT]


# Short answers and one tool choice need little thinking; less of it is most of the speed.
_LOW_EFFORT: dict[WireFormat, dict[str, object]] = {
    WireFormat.ANTHROPIC: {"output_config": {"effort": "low"}}, WireFormat.OPENAI: {"reasoning_effort": "low"},
}
# Models that answered only without the effort field; found out once per process.
_no_effort: set[tuple[str, str]] = set()
_NO_EFFORT_MAX = 200


async def _request(target: ModelTarget, path: str, body: dict[str, object]) -> dict[str, object]:
    """Ask for low effort; a model that refuses the field is asked again without it and remembered."""
    model = (target.base_url, target.model_name)
    if model in _no_effort:
        return await _send(target, "POST", path, body)
    try:
        return await _send(target, "POST", path, {**body, **_LOW_EFFORT[target.preset.wire]})
    except ProviderError as exc:
        if exc.fault is not ProviderFault.REQUEST:
            raise
    answer = await _send(target, "POST", path, body)
    if len(_no_effort) < _NO_EFFORT_MAX:
        _no_effort.add(model)
    return answer


async def complete(target: ModelTarget, system: str, turns: list[Turn], tools: tuple[ToolSpec, ...]) -> Completion:
    """One model step; raises ``ProviderError`` when it gave no usable answer."""
    if target.preset.wire is WireFormat.ANTHROPIC:
        return _read_anthropic(await _request(target, "/messages", _anthropic_body(target, system, turns, tools)))
    return _read_openai(await _request(target, "/chat/completions", _openai_body(target, system, turns, tools)))


def _anthropic_message(turn: Turn) -> dict[str, object]:
    if turn.raw is not None:
        return turn.raw
    if turn.results:
        return {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": r.call_id, "content": r.content, "is_error": r.is_error}
            for r in turn.results
        ]}
    if turn.answer_text:
        return {"role": "assistant", "content": turn.answer_text}
    return {"role": "user", "content": turn.user_text}


def _anthropic_body(
    target: ModelTarget, system: str, turns: list[Turn], tools: tuple[ToolSpec, ...]
) -> dict[str, object]:
    return {
        "model": target.model_name,
        "max_tokens": MAX_ANSWER_TOKENS,
        # The instructions and tools never change, so the provider can bill them once per few minutes.
        "cache_control": {"type": "ephemeral"},
        "system": system,
        "tools": [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools],
        "messages": [_anthropic_message(turn) for turn in turns],
    }


def _count(usage: object, *names: str) -> int:
    values = [usage.get(name) for name in names] if isinstance(usage, dict) else []
    return sum(value for value in values if type(value) is int and value > 0)


def _read_anthropic(data: dict[str, object]) -> Completion:
    stop, content = data.get("stop_reason"), data.get("content")
    if stop == "refusal":
        raise ProviderError(ProviderFault.REFUSED)
    if not isinstance(content, list):
        raise ProviderError(ProviderFault.ANSWER)
    blocks = [block for block in content if isinstance(block, dict)]
    text = "".join(str(block.get("text") or "") for block in blocks if block.get("type") == "text")
    calls = tuple(
        ToolCall(str(b.get("id") or ""), str(b.get("name") or ""), b["input"] if isinstance(b.get("input"), dict) else None)
        for b in blocks if b.get("type") == "tool_use"
    ) if stop == "tool_use" else ()
    tokens = _count(
        data.get("usage"), "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"
    )
    return Completion(text.strip(), calls, tokens, {"role": "assistant", "content": content})


def _openai_messages(turn: Turn) -> list[dict[str, object]]:
    if turn.raw is not None:
        return [turn.raw]
    if turn.results:
        return [{"role": "tool", "tool_call_id": r.call_id, "content": r.content} for r in turn.results]
    if turn.answer_text:
        return [{"role": "assistant", "content": turn.answer_text}]
    return [{"role": "user", "content": turn.user_text}]


def _openai_body(
    target: ModelTarget, system: str, turns: list[Turn], tools: tuple[ToolSpec, ...]
) -> dict[str, object]:
    return {
        "model": target.model_name,
        target.preset.limit_field: MAX_ANSWER_TOKENS,
        "messages": [{"role": "system", "content": system}, *(m for turn in turns for m in _openai_messages(turn))],
        "tools": [
            {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in tools
        ],
    }


def _json_object(raw: object) -> dict[str, object] | None:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(str(raw or "{}"))
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _openai_call(raw: object) -> ToolCall | None:
    function = raw.get("function") if isinstance(raw, dict) else None
    if not isinstance(function, dict):
        return None
    return ToolCall(str(raw.get("id") or ""), str(function.get("name") or ""), _json_object(function.get("arguments")))


# Besides the calls, some reasoning models want their own reasoning fields back; other fields are refused by some.
_OPENAI_REPLAYED = ("tool_calls", "reasoning_content", "reasoning_details")


def _read_openai(data: dict[str, object]) -> Completion:
    choices = data.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else None
    message = choice.get("message") if isinstance(choice, dict) else None
    if not isinstance(message, dict):
        raise ProviderError(ProviderFault.ANSWER)
    if message.get("refusal") or choice.get("finish_reason") == "content_filter":
        raise ProviderError(ProviderFault.REFUSED)
    raw_calls = message.get("tool_calls")
    calls = tuple(c for c in map(_openai_call, raw_calls) if c is not None) if isinstance(raw_calls, list) else ()
    content = message.get("content")
    usage = data.get("usage")
    text = content.strip() if isinstance(content, str) else ""
    kept = {name: message[name] for name in _OPENAI_REPLAYED if message.get(name)}
    raw = {"role": "assistant", "content": content, **kept}
    return Completion(text, calls, _count(usage, "prompt_tokens", "completion_tokens"), raw)
