"""Open an uploaded export of another bot: an SQL file, or an archive that holds one.

The file comes from outside: members are read in place (nothing is unpacked to disk), sizes are bounded, and
only the known files are looked at. The bot's own settings are read as text, never run.
"""

from __future__ import annotations

import gzip
import io
import json
import re
import tarfile
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import IO, Any

from app.services.bot_migration import ddbot, mirza, pasarguardbot
from app.services.bot_migration.mysql_dump import DumpError, read_tables
from app.services.bot_migration.source_data import BOT_TOKEN, SourceData, json_value, past_moment, telegram_id, whole
from app.services.ssl_certs import is_valid_domain, normalize_domain

MAX_SQL_BYTES = 4 * 1024 * 1024 * 1024
MAX_SMALL_FILE_BYTES = 256 * 1024
MAX_MEMBERS = 400_000
SOURCE_FILE = "pgclock_source.json"

UNKNOWN_FILE = "این فایل شناخته نشد؛ فایل دیتابیس (‎.sql) یا بکاپ (‎.zip) ربات قبلی را بدهید."
UNKNOWN_BOT = "دیتابیس این فایل مال میرزا، فاکسیما، PasarguardBot یا ddbot نیست."
NO_SHOP_WALLETS = "کیف پول مشتری‌ها در این فایل نبود؛ بکاپ ربات همان نماینده را بدهید."
DAMAGED_FILE = "فایل خراب است یا کامل آپلود نشده؛ دوباره امتحان کنید."
_DAMAGED = (zipfile.BadZipFile, tarfile.TarError, gzip.BadGzipFile, EOFError, OSError, NotImplementedError)
NO_USERS = "در این فایل هیچ کاربری پیدا نشد؛ بکاپ کامل بگیرید."

_SHOP_WALLET = re.compile(r"(?:^|/)vpnbot/([^/]+)/data/(\d{1,20})/\2\.json$")
_ONE_SHOP_WALLET = re.compile(r"^(?:.*/)?data/(\d{1,20})/\1\.json$")
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Z_][A-Z0-9_]*)\s*=\s*(.*?)\s*$")
_BOT_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,31}")


class BundleError(ValueError):
    """The uploaded file cannot be used; the message is safe to show."""


@dataclass(slots=True)
class BotIdentity:
    """How the old bot signs in to Telegram, when the export says so. Never logged or shown."""

    token: str = field(default="", repr=False)
    username: str = ""
    admin_ids: list[int] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ExportInfo:
    """What the export command wrote about its run; None = the file does not say (a bot's own backup)."""

    is_bot_stopped: bool | None = None
    exported_at: datetime | None = None


@dataclass(slots=True)
class Bundle:
    data: SourceData
    identity: BotIdentity
    export: ExportInfo = field(default_factory=ExportInfo)


@dataclass(slots=True)
class _Archive:
    names: dict[str, int]  # member -> size
    open: Callable[[str], IO[bytes]]


def _identity(token: object, username: object, admins: object) -> BotIdentity:
    name = str(username or "").strip().strip("'\"").lstrip("@")
    ids = [found for part in re.split(r"[\s,;|\[\]]+", str(admins or "").strip("'\"")) if (found := telegram_id(part))]
    raw = str(token or "").strip().strip("'\"")
    return BotIdentity(
        token=raw if BOT_TOKEN.fullmatch(raw) else "", username=name if _BOT_NAME.fullmatch(name) else "",
        admin_ids=list(dict.fromkeys(ids)),
    )


def _env_identity(text: str) -> BotIdentity:
    values = {m.group(1): m.group(2) for line in text.splitlines() if (m := _ENV_LINE.match(line))}
    return _identity(
        values.get("BOT_TOKEN") or values.get("TELEGRAM_BOT_TOKEN"),
        values.get("BOT_USERNAME") or values.get("BOT_TAG") or values.get("TELEGRAM_BOT_USERNAME"),
        values.get("ADMIN_ID") or values.get("ADMIN_IDS") or values.get("TELEGRAM_ADMIN_ID"),
    )


def _small_text(archive: _Archive, name: str) -> str:
    if archive.names[name] > MAX_SMALL_FILE_BYTES:
        return ""
    with archive.open(name) as handle:
        return handle.read(MAX_SMALL_FILE_BYTES).decode("utf-8", errors="replace")


def _source_note(archive: _Archive) -> dict[str, Any] | None:
    """The note ``scripts/migration_export.sh`` puts beside the database."""
    for name in archive.names:
        if name.rsplit("/", 1)[-1] != SOURCE_FILE:
            continue
        try:
            values = json.loads(_small_text(archive, name))
        except ValueError:
            continue
        if isinstance(values, dict):
            return values
    return None


def _archive_identity(archive: _Archive, note: dict[str, Any] | None) -> BotIdentity:
    if note is not None:
        return _identity(note.get("bot_token"), note.get("bot_username"), note.get("admin_ids"))
    for name in archive.names:
        if name.rsplit("/", 1)[-1] == ".env":
            return _env_identity(_small_text(archive, name))
    return BotIdentity()


def _export_info(note: dict[str, Any] | None) -> ExportInfo:
    stopped = note.get("bot_stopped") if note is not None else None
    return ExportInfo(
        is_bot_stopped=stopped if isinstance(stopped, bool) else None,
        exported_at=past_moment(note.get("exported_at")) if note is not None else None,
    )


def _link_domain(note: dict[str, Any] | None) -> str:
    """The host of the old bot's own links; its folder, if any, does not matter to the links."""
    domain = normalize_domain(str((note or {}).get("link_domain") or "").split("//")[-1].split("/")[0])
    return domain if is_valid_domain(domain) else ""


def _shop_balances(archive: _Archive) -> dict[str, dict[int, int]]:
    """Wallets kept as files in a representative bot's folder: folder -> Telegram id -> balance."""
    found: dict[str, dict[int, int]] = {}
    for name in archive.names:
        match = _SHOP_WALLET.search(name)
        if match is None:
            continue
        folder = found.setdefault(match.group(1).lower(), {})
        try:
            content = json.loads(_small_text(archive, name))
        except ValueError:
            continue
        tid = telegram_id(match.group(2))
        if tid is not None and isinstance(content, dict):
            folder[tid] = whole(content.get("Balance"))
    # A representative bot nobody has a wallet in still counts as «exported».
    for name in archive.names:
        parts = name.split("/")
        if "vpnbot" in parts[:-1]:
            folder = parts[parts.index("vpnbot") + 1]
            if folder and "." not in folder:
                found.setdefault(folder.lower(), {})
    return found


def read_shop_wallets(path: Path) -> dict[int, int]:
    """The customers' wallets in a backup of a single representative's bot."""
    try:
        with _open_archive(path) as archive:
            if archive is None or len(archive.names) > MAX_MEMBERS:
                raise BundleError(NO_SHOP_WALLETS)
            members = [(name, found) for name in archive.names if (found := _ONE_SHOP_WALLET.match(name))]
            if not members:
                raise BundleError(NO_SHOP_WALLETS)
            if len({name[: -len(f"{found[1]}/{found[1]}.json")] for name, found in members}) > 1:
                raise BundleError("این فایل مال چند ربات است؛ بکاپ همان یک نماینده را بدهید.")
            wallets: dict[int, int] = {}
            for name, found in members:
                tid, content = telegram_id(found[1]), json_value(_small_text(archive, name))
                if tid is None or not isinstance(content, dict):
                    raise BundleError("یکی از کیف پول‌های این بکاپ خوانده نشد؛ فایل سالم بدهید.")
                wallets[tid] = whole(content.get("Balance"))
            return wallets
    except _DAMAGED as exc:
        raise BundleError(DAMAGED_FILE) from exc


def _main_sql(names: dict[str, int]) -> str:
    """The database file: the largest one, because some backups carry small helper scripts."""
    files = [name for name in names if name.lower().endswith((".sql", ".sql.gz"))]
    if not files:
        raise BundleError(UNKNOWN_FILE)
    return max(files, key=lambda name: names[name])


@contextmanager
def _open_archive(path: Path) -> Iterator[_Archive | None]:
    """The members of a zip or tar file; None when the file is neither."""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zipped:
            infos = [info for info in zipped.infolist() if not info.is_dir()]
            if any(info.flag_bits & 0x1 for info in infos):
                raise BundleError("این فایل زیپ رمز دارد؛ نسخهٔ بدون رمز را آپلود کنید.")
            yield _Archive({info.filename: info.file_size for info in infos}, zipped.open)
        return
    if not tarfile.is_tarfile(path):
        yield None
        return
    with tarfile.open(path) as tarred:
        members = {member.name: member for member in tarred if member.isfile()}

        def read(name: str) -> IO[bytes]:
            handle = tarred.extractfile(members[name])
            if handle is None:
                raise BundleError(UNKNOWN_FILE)
            return handle

        yield _Archive({name: member.size for name, member in members.items()}, read)


class _Bounded(io.RawIOBase):
    """Stops a compressed file that unpacks to far more than its size suggests."""

    def __init__(self, inner: IO[bytes]) -> None:
        self._inner, self._left = inner, MAX_SQL_BYTES

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: memoryview) -> int:  # type: ignore[override]  # the stub names the wider Buffer
        chunk = self._inner.read(len(buffer))
        self._left -= len(chunk)
        if self._left < 0:
            raise BundleError("فایل دیتابیس بیش از حد مجاز بزرگ است.")
        buffer[: len(chunk)] = chunk
        return len(chunk)


def _wanted() -> dict[str, set[str]]:
    wanted = {table: set(columns) for table, columns in mirza.COLUMNS.items()}
    for reader in (pasarguardbot, ddbot):
        for table, columns in reader.COLUMNS.items():
            wanted.setdefault(table, set()).update(columns)
    return wanted


def _read_data(raw: IO[bytes], balances: dict[str, dict[int, int]]) -> SourceData:
    packed = io.BufferedReader(raw) if isinstance(raw, io.RawIOBase) else raw
    head = packed.peek(2)[:2] if isinstance(packed, io.BufferedReader) else b""
    source: IO[bytes] = gzip.GzipFile(fileobj=packed) if head == b"\x1f\x8b" else packed
    text = io.TextIOWrapper(io.BufferedReader(_Bounded(source)), encoding="utf-8", errors="replace", newline="")
    tables = read_tables(text, _wanted())
    if mirza.is_mirza_family(tables):
        data = mirza.read_mirza(tables, balances)
    elif pasarguardbot.is_pasarguardbot(tables):
        data = pasarguardbot.read_pasarguardbot(tables)
    elif ddbot.is_ddbot(tables):
        data = ddbot.read_ddbot(tables)
    else:
        raise BundleError(UNKNOWN_BOT)
    if not data.users:
        raise BundleError(NO_USERS)
    return data


def read_bundle(path: Path) -> Bundle:
    """Read the export at ``path``; ``BundleError`` with a safe message when it cannot be used."""
    try:
        with _open_archive(path) as archive:
            if archive is None:
                with path.open("rb") as handle:
                    return Bundle(_read_data(handle, {}), BotIdentity())
            if len(archive.names) > MAX_MEMBERS:
                raise BundleError("تعداد فایل‌های این بکاپ بیش از حد مجاز است.")
            note = _source_note(archive)
            identity, balances = _archive_identity(archive, note), _shop_balances(archive)
            with archive.open(_main_sql(archive.names)) as raw:
                data = _read_data(io.BufferedReader(raw), balances)  # type: ignore[arg-type]
                data.link_domain = _link_domain(note)
                return Bundle(data, identity, _export_info(note))
    except DumpError as exc:
        raise BundleError(str(exc)) from exc
    except _DAMAGED as exc:
        raise BundleError(DAMAGED_FILE) from exc
