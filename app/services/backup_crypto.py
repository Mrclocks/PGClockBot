"""Encrypt a whole backup file with the owner's passphrase, and open it again.

Every backup carries the key that opens the secrets inside it, so a copy outside the server is only safe
as a whole. The file is AES-256-GCM in chunks: any size works in little memory, and a changed, reordered
or cut file is refused. The key comes from the passphrase through scrypt; there is no other way in.

Layout: magic, salt, nonce prefix, then chunks. A chunk's nonce holds its number and its additional data
says whether it is the last one.
"""

from __future__ import annotations

import os
import secrets
import struct
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"PGCLOCK-ENC-1\n"
SUFFIX = ".enc"
MIN_PASSPHRASE = 10
MAX_PASSPHRASE = 200
CHUNK_BYTES = 1024 * 1024
_SALT_BYTES = 16
_PREFIX_BYTES = 8
_TAG_BYTES = 16
_SCRYPT_COST = 2**15

NEEDS_PASSPHRASE_MESSAGE = "این بکاپ رمزدار است؛ رمز بکاپ را وارد کنید."
WRONG_PASSPHRASE_MESSAGE = "رمز بکاپ درست نیست یا فایل ناقص یا دست‌کاری شده است."


class BackupPassphraseError(ValueError):
    """The passphrase is missing or does not open the file; the message is safe to show."""


def normalize_passphrase(value: str) -> str:
    """The passphrase as it is used; ValueError when it is too weak to protect a file outside the server."""
    cleaned = (value or "").strip()
    if not MIN_PASSPHRASE <= len(cleaned) <= MAX_PASSPHRASE:
        raise ValueError("رمز بکاپ باید ۱۰ تا ۲۰۰ کاراکتر باشد.")
    return cleaned


def is_encrypted(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(len(MAGIC)) == MAGIC


def _cipher(passphrase: str, salt: bytes) -> AESGCM:
    key = Scrypt(salt=salt, length=32, n=_SCRYPT_COST, r=8, p=1).derive(passphrase.strip().encode("utf-8"))
    return AESGCM(key)


def _numbered(chunks: Iterable[bytes]) -> Iterator[tuple[int, bytes, bytes]]:
    """(number, chunk, additional data), with the last chunk marked."""
    number, held = 0, None
    for chunk in chunks:
        if held is not None:
            yield number, held, b"more"
            number += 1
        held = chunk
    yield number, held if held is not None else b"", b"last"


def _write_private(dest: Path, header: bytes, blocks: Iterable[bytes]) -> None:
    """Write ``dest`` readable by this service only; a failure leaves no partial file."""
    handle = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(header)
            for block in blocks:
                out.write(block)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


def _chunks(source: BinaryIO, size: int) -> Iterator[bytes]:
    return iter(lambda: source.read(size), b"")


def encrypt_file(source: Path, dest: Path, passphrase: str) -> None:
    salt, prefix = secrets.token_bytes(_SALT_BYTES), secrets.token_bytes(_PREFIX_BYTES)
    seal: Callable[..., bytes] = _cipher(passphrase, salt).encrypt
    with source.open("rb") as plain:
        _write_private(dest, MAGIC + salt + prefix, (
            seal(prefix + struct.pack(">I", number), chunk, mark)
            for number, chunk, mark in _numbered(_chunks(plain, CHUNK_BYTES))
        ))


def decrypt_file(source: Path, dest: Path, passphrase: str) -> None:
    """Open ``source`` into ``dest``; BackupPassphraseError when the passphrase or the file is wrong."""
    if not (passphrase or "").strip():
        raise BackupPassphraseError(NEEDS_PASSPHRASE_MESSAGE)
    with source.open("rb") as sealed:
        header = sealed.read(len(MAGIC) + _SALT_BYTES + _PREFIX_BYTES)
        salt, prefix = header[len(MAGIC):-_PREFIX_BYTES], header[-_PREFIX_BYTES:]
        if not header.startswith(MAGIC) or len(salt) != _SALT_BYTES:
            raise BackupPassphraseError(WRONG_PASSPHRASE_MESSAGE)
        unseal: Callable[..., bytes] = _cipher(passphrase, salt).decrypt
        try:
            _write_private(dest, b"", (
                unseal(prefix + struct.pack(">I", number), chunk, mark)
                for number, chunk, mark in _numbered(_chunks(sealed, CHUNK_BYTES + _TAG_BYTES))
            ))
        except InvalidTag:
            raise BackupPassphraseError(WRONG_PASSPHRASE_MESSAGE) from None


def open_received(received: Path, passphrases: Iterable[str]) -> None:
    """Replace an encrypted upload by its plain archive, trying each passphrase; plain files stay as they are."""
    if not is_encrypted(received):
        return
    opened = received.with_name(received.name + ".open")
    error = BackupPassphraseError(NEEDS_PASSPHRASE_MESSAGE)
    for passphrase in dict.fromkeys(filter(None, passphrases)):
        try:
            decrypt_file(received, opened, passphrase)
        except BackupPassphraseError as exc:
            error = exc
            continue
        opened.replace(received)
        return
    raise error
