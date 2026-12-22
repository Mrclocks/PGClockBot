"""The inbounds of the PasarGuard cores with their protocol, transport and security."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from app.services.pasarguard import PasarGuardError, as_any_list, as_list

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class InboundRow:
    tag: str
    protocol: str = ""
    network: str = ""
    security: str = ""
    fingerprint: str = ""


def _known(value: Any) -> str:
    """PasarGuard answers «none» for a missing part."""
    text = str(value or "").strip()
    return "" if text.lower() == "none" else text


def _tag(item: Any) -> str:
    return str(item.get("tag") or "") if isinstance(item, Mapping) else str(item or "")


async def inbound_tags(client: Any) -> list[str]:
    """Every inbound's tag this account may use."""
    return [tag for tag in map(_tag, as_any_list(await client.get_inbounds(), "inbounds")) if tag]


async def load_inbounds(client: Any) -> list[InboundRow]:
    """Every inbound by tag; without the details, which older panels do not have, only the tags."""
    tags = await inbound_tags(client)
    try:
        details = {_tag(item): item for item in as_list(await client.get_inbounds_details(), "inbounds")}
    except (PasarGuardError, httpx.HTTPError):
        logger.warning("PasarGuard inbound details are not available", exc_info=True)
        details = {}
    return [
        InboundRow(tag, **{key: _known(details.get(tag, {}).get(key)) for key in
                           ("protocol", "network", "security", "fingerprint")})
        for tag in tags
    ]
