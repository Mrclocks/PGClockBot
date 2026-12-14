from __future__ import annotations

"""Generate subscription QR codes, with the shop's optional branded background and code size.

The size setting changes how much of the picture the code takes, not the picture itself: the
large code is the reference and keeps today's look, a medium or small code sits in the same
picture with a wider margin, so more of a background image shows around it.
"""

import logging
from collections.abc import Mapping
from io import BytesIO
from pathlib import Path
from typing import Any

import qrcode
from PIL import Image, ImageDraw
from qrcode.constants import ERROR_CORRECT_H

from app.config import DATA_DIR

logger = logging.getLogger(__name__)

UPLOADS_DIR = DATA_DIR / "uploads"

QR_SIZE_KEY = "qr_size"
QR_BACKGROUND_KEY = "qr_background"
QR_SIZE_LARGE = "large"
QR_SIZE_MEDIUM = "medium"
QR_SIZE_SMALL = "small"
# (value, Persian label), largest first: the web select and the bot's choice cycle offer these.
QR_SIZE_CHOICES: tuple[tuple[str, str], ...] = (
    (QR_SIZE_LARGE, "بزرگ"),
    (QR_SIZE_MEDIUM, "متوسط"),
    (QR_SIZE_SMALL, "کوچک"),
)
# Width of the code as a share of the large code's width.
QR_SIZE_SCALE: dict[str, float] = {QR_SIZE_LARGE: 1.0, QR_SIZE_MEDIUM: 0.8, QR_SIZE_SMALL: 0.6}

# On a background the code is shrunk a little and framed, so the branded image stays visible.
BACKGROUND_SHRINK = 0.82
BACKGROUND_MARGIN = 140
PLATE_PADDING = 20
PLATE_RADIUS = 18
PLATE_FILL = (255, 255, 255, 230)
WHITE = (255, 255, 255, 255)


def uploads_dir() -> Path:
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    return UPLOADS_DIR


def resolve_media_path(relative: str | None) -> Path | None:
    if not relative:
        return None
    rel = str(relative).strip().lstrip("/").replace("\\", "/")
    if not rel or ".." in rel:
        return None
    path = DATA_DIR / rel
    if path.is_file():
        return path
    # also allow uploads/foo stored as bare filename
    alt = uploads_dir() / Path(rel).name
    return alt if alt.is_file() else None


def qr_size_value(raw: Any) -> str:
    """The stored size when it is one of the choices, else «large» (the size before the setting existed)."""
    value = str(raw or "").strip().lower()
    return value if value in QR_SIZE_SCALE else QR_SIZE_LARGE


def _render(qr: qrcode.QRCode, box_size: int) -> Image.Image:
    qr.box_size = box_size
    return qr.make_image(fill_color="black", back_color="white").convert("RGBA")


def _centered_on_white(code: Image.Image, side: int) -> Image.Image:
    canvas = Image.new("RGBA", (side, side), WHITE)
    canvas.paste(code, ((side - code.size[0]) // 2, (side - code.size[1]) // 2))
    return canvas


def _on_background(code: Image.Image, *, side: int, background: Path) -> Image.Image:
    """The code on a rounded white plate, centred on the background cover-fitted to a square."""
    bg = Image.open(background).convert("RGBA")
    canvas = Image.new("RGBA", (side, side), WHITE)
    bw, bh = bg.size
    scale = max(side / bw, side / bh)
    nw, nh = int(bw * scale), int(bh * scale)
    bg = bg.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas.paste(bg, ((side - nw) // 2, (side - nh) // 2))
    pw, ph = code.size[0] + PLATE_PADDING * 2, code.size[1] + PLATE_PADDING * 2
    plate = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    ImageDraw.Draw(plate).rounded_rectangle((0, 0, pw - 1, ph - 1), radius=PLATE_RADIUS, fill=PLATE_FILL)
    px, py = (side - pw) // 2, (side - ph) // 2
    canvas.paste(plate, (px, py), plate)
    canvas.paste(code, (px + PLATE_PADDING, py + PLATE_PADDING), code)
    return canvas


def _shrunk(image: Image.Image, factor: float) -> Image.Image:
    width = max(1, int(image.size[0] * factor))
    height = max(1, int(image.size[1] * factor))
    return image.resize((width, height), Image.Resampling.LANCZOS)


def make_subscription_qr(
    url: str,
    *,
    background: str | None = None,
    size: str = QR_SIZE_LARGE,
    box_size: int = 10,
    border: int = 2,
) -> BytesIO:
    """Return PNG bytes of a QR for the subscription URL.

    ``box_size`` is the module size of the large code; a smaller ``size`` draws whole, smaller
    modules (no resampling, so the code stays sharp) in a picture of the large code's size.
    """
    qr = qrcode.QRCode(version=None, error_correction=ERROR_CORRECT_H, box_size=box_size, border=border)
    qr.add_data(url)
    qr.make(fit=True)
    full_side = _render(qr, box_size).size[0]
    code_box = max(1, round(box_size * QR_SIZE_SCALE[qr_size_value(size)]))
    code = _render(qr, code_box)
    out_img = _centered_on_white(code, full_side) if code_box != box_size else code

    bg_path = resolve_media_path(background)
    if bg_path:
        try:
            side = int(full_side * BACKGROUND_SHRINK) + BACKGROUND_MARGIN
            out_img = _on_background(_shrunk(code, BACKGROUND_SHRINK), side=side, background=bg_path)
        except (OSError, ValueError, Image.DecompressionBombError):
            logger.warning("QR background not usable; sending the plain code", exc_info=True)

    buf = BytesIO()
    out_img.convert("RGB").save(buf, format="PNG", optimize=True)
    buf.seek(0)
    buf.name = "subscription_qr.png"
    return buf


def make_shop_qr(url: str, ui: Mapping[str, Any] | None, *, box_size: int = 10) -> BytesIO:
    """The QR as the shop set it up: its background image and code size from ``ui``."""
    settings = ui or {}
    background = str(settings.get(QR_BACKGROUND_KEY) or "").strip() or None
    return make_subscription_qr(
        url, background=background, size=qr_size_value(settings.get(QR_SIZE_KEY)), box_size=box_size
    )
