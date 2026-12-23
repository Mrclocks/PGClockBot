"""A visual signature of a receipt photo that survives resizing and recompression.

Telegram recompresses photos and people send the same receipt from two chats, so equal bytes miss it. The
signature marks, on a fine grid, where the picture gets clearly brighter or darker from left to right.

Receipts of one bank share a template and differ only in a few digits, so a coarse hash calls every one of
them equal. The grid is fine enough to see the digits, and callers compare only receipts of the same amount.
A cropped photo or a photo of a screen is not recognized. A match is a hint for a person, never proof.
"""

from __future__ import annotations

import io
import logging

from PIL import Image

logger = logging.getLogger(__name__)

GRID_WIDTH, GRID_HEIGHT = 64, 128
_PLANE_BYTES = GRID_WIDTH * GRID_HEIGHT // 8
SIGNATURE_BYTES = 2 * _PLANE_BYTES
# Brightness steps smaller than this are compression noise.
_EDGE = 8
# Share of differing marks. On rendered receipts, copies of one stayed under 0.07 and two receipts of the
# same bank, amount and payee were over 0.10 (tests/test_receipt_signature.py).
SIMILAR_BELOW = 0.08
# A page with almost nothing on it looks like any other.
_MIN_MARKS = 200
MAX_PIXELS = 40_000_000


def signature_of(data: bytes) -> bytes | None:
    """The signature of an image, or None when it cannot be read. CPU work: call it in a thread."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.width * image.height > MAX_PIXELS:
                return None
            pixels = image.convert("L").resize((GRID_WIDTH + 1, GRID_HEIGHT), Image.Resampling.LANCZOS).tobytes()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        logger.debug("receipt signature: unreadable image", exc_info=True)
        return None
    brighter = darker = 0
    for row in range(GRID_HEIGHT):
        start = row * (GRID_WIDTH + 1)
        for column in range(start, start + GRID_WIDTH):
            step = pixels[column + 1] - pixels[column]
            brighter = (brighter << 1) | (step > _EDGE)
            darker = (darker << 1) | (step < -_EDGE)
    if (brighter | darker).bit_count() < _MIN_MARKS:
        return None
    return brighter.to_bytes(_PLANE_BYTES, "big") + darker.to_bytes(_PLANE_BYTES, "big")


def looks_same(first: bytes | None, second: bytes | None) -> bool:
    """Whether two signatures are probably of the same receipt."""
    if not first or not second or len(first) != SIGNATURE_BYTES or len(second) != SIGNATURE_BYTES:
        return False
    one, two = int.from_bytes(first, "big"), int.from_bytes(second, "big")
    return (one ^ two).bit_count() < SIMILAR_BELOW * (one | two).bit_count()
