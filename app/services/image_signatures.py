"""Whether an uploaded settings image really is the format its file extension names."""

from __future__ import annotations

_JPEG = (b"\xff\xd8\xff",)
_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": _JPEG,
    ".jpeg": _JPEG,
    ".gif": (b"GIF87a", b"GIF89a"),
}


def matches_image_extension(extension: str, content: bytes) -> bool:
    """True when ``content`` starts with the magic bytes of ``extension`` (png, jpg, gif, webp)."""
    ext = extension.lower()
    if ext == ".webp":
        return len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"
    return content.startswith(_SIGNATURES.get(ext, ()))
