"""Reading a JSON object from a Mini App request."""

from __future__ import annotations

from fastapi import HTTPException, Request


async def json_object(request: Request) -> dict:
    """The body as an object; anything else is a 400 with a safe message."""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "درخواست نامعتبر است") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "درخواست نامعتبر است")
    return body
