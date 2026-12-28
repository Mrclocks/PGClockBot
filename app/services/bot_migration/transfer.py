"""Receive the old bot's export straight from its own server, sealed for this panel only.

The wizard shows one command with a random code. The old server encrypts and authenticates the export with
keys made from that code and sends it here; the code itself never travels. So plain HTTP is safe for the
customer data, nobody else can send a file, and the code dies after one accepted export or its time limit.

Sealed file: ``Salted__`` + salt, then AES-256-CTR as ``openssl enc -pbkdf2 -md sha256`` writes it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.config import DATA_DIR
from app.py_compat import file_digest
from app.services.backup_env import write_private_file

logger = logging.getLogger(__name__)

TRANSFER_FILE = DATA_DIR / "bot_migration" / "transfer.json"
CODE_TTL_SEC = 3 * 60 * 60
PBKDF2_ROUNDS = 100_000
_MAGIC = b"Salted__"
_HEADER_BYTES = 16
_CHUNK = 1024 * 1024
_CODE = re.compile(r"[0-9a-f]{64}")


class TransferRefused(ValueError):
    """The sent file is not from the command shown here, or it was changed on the way."""


@dataclass(frozen=True, slots=True)
class TransferCode:
    code: str
    expires_at: float


def _derive(label: str, code: str) -> str:
    return hashlib.sha256(f"{label}:{code}".encode()).hexdigest()


def current_code() -> TransferCode | None:
    try:
        saved = json.loads(TRANSFER_FILE.read_text(encoding="utf-8"))
        code, expires_at = str(saved["code"]), float(saved["expires_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return TransferCode(code, expires_at) if _CODE.fullmatch(code) and expires_at > time.time() else None


def ensure_code() -> TransferCode:
    """The live code, or a new one when there is none."""
    found = current_code()
    if found is None:
        found = TransferCode(secrets.token_hex(32), time.time() + CODE_TTL_SEC)
        TRANSFER_FILE.parent.mkdir(parents=True, exist_ok=True)
        write_private_file(TRANSFER_FILE, json.dumps({"code": found.code, "expires_at": found.expires_at}))
    return found


def drop_code() -> None:
    TRANSFER_FILE.unlink(missing_ok=True)


def sender_known(sender_id: str) -> bool:
    """True when the caller proves it holds the live code; checked before any of the file is read."""
    live = current_code()
    return live is not None and secrets.compare_digest(sender_id.encode(), _derive("id", live.code).encode())


def _file_digest(path: Path) -> str:
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def open_sealed(sealed: Path, target: Path, seal: str) -> None:
    """Check the seal of the whole file, then decrypt it to ``target``. Blocking: run in a thread."""
    live = current_code()
    if live is None:
        raise TransferRefused("مهلت این دستور تمام شده؛ صفحهٔ مهاجرت را تازه کنید و دستور تازه را اجرا کنید.")
    expected = hashlib.sha256(f"{_derive('mac', live.code)}{_file_digest(sealed)}".encode()).hexdigest()
    if not secrets.compare_digest(expected.encode(), seal.encode()):
        raise TransferRefused("فایل در مسیر تغییر کرده یا ناقص رسیده؛ دستور را دوباره اجرا کنید.")
    with sealed.open("rb") as source:
        header = source.read(_HEADER_BYTES)
        if not header.startswith(_MAGIC) or len(header) != _HEADER_BYTES:
            raise TransferRefused("قالب فایل رسیده درست نیست؛ دستور را دوباره اجرا کنید.")
        password = _derive("enc", live.code).encode()
        material = hashlib.pbkdf2_hmac("sha256", password, header[len(_MAGIC):], PBKDF2_ROUNDS, dklen=48)
        cipher = Cipher(algorithms.AES(material[:32]), modes.CTR(material[32:])).decryptor()
        target.touch(mode=0o600)
        with target.open("wb") as opened:
            while chunk := source.read(_CHUNK):
                opened.write(cipher.update(chunk))
            opened.write(cipher.finalize())
