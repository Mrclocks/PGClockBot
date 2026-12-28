"""Read a request body of a public address without holding more than its limit in memory."""

from __future__ import annotations

from fastapi import Request


async def bounded_body(request: Request, limit: int) -> bytes | None:
    """The body, or ``None`` as soon as it passes ``limit`` bytes."""
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            return None
        body.extend(chunk)
    return bytes(body)
