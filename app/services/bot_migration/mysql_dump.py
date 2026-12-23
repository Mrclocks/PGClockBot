"""Read chosen tables out of a MySQL or MariaDB text dump without a database server.

The dump is untrusted input: nothing in it is executed. It is read as a stream, statements are cut at their
real end (quotes and comments are respected), and only the asked tables and columns are kept in memory.
Dumps without column names in ``INSERT`` take the order from the table's ``CREATE TABLE``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import TextIO

Row = dict[str, str | None]
Tables = dict[str, list[Row]]

READ_CHARS = 1024 * 1024
MAX_STATEMENT_CHARS = 256 * 1024 * 1024
MAX_ROWS = 3_000_000
TRUNCATED = "فایل دیتابیس ناقص است و وسط یک دستور تمام شده؛ دوباره بکاپ بگیرید."

_MARK = re.compile(r"['\"`;]|/\*|(?:^|(?<=\n))(?:--|#)")
_QUOTE_END = {
    "'": re.compile(r"[^'\\]*(?:(?:\\.|'')[^'\\]*)*'(?!')", re.DOTALL),
    '"': re.compile(r'[^"\\]*(?:(?:\\.|"")[^"\\]*)*"(?!")', re.DOTALL),
    "`": re.compile(r"[^`]*(?:``[^`]*)*`(?!`)"),
}
_NAME = r"(?:`[^`]+`|[\w$]+)"
_CREATE = re.compile(rf"\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:{_NAME}\.)?({_NAME})\s*\(", re.IGNORECASE)
_COLUMN_LINE = re.compile(r"\s*`([^`]+)`\s+\w")
_INSERT = re.compile(
    rf"\s*(?:INSERT|REPLACE)\s+(?:IGNORE\s+)?INTO\s+(?:{_NAME}\.)?({_NAME})\s*(\([^)]*\))?\s*VALUES\s*", re.IGNORECASE
)
_VALUE = re.compile(
    r"\s*(?:(NULL)|([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)|(?:_\w+\s*|[nNbB])?'([^'\\]*(?:(?:\\.|'')[^'\\]*)*)'"
    r"|0x([0-9A-Fa-f]*)|(TRUE|FALSE))\s*([,)])",
    re.DOTALL | re.IGNORECASE,
)
_ROW_START = re.compile(r"\s*,?\s*\(")
_ESCAPE = re.compile(r"\\(.)|''", re.DOTALL)
_ESCAPED = {"n": "\n", "r": "\r", "t": "\t", "0": "\0", "b": "\b", "Z": "\x1a"}


class DumpError(ValueError):
    """The dump cannot be read; the message is safe to show."""


def _more(stream: TextIO, buffer: str) -> str | None:
    chunk = stream.read(READ_CHARS)
    if not chunk:
        return None
    if len(buffer) + len(chunk) > MAX_STATEMENT_CHARS:
        raise DumpError("یک دستور در فایل دیتابیس بیش از حد بزرگ است.")
    return buffer + chunk


def _skip_mark(buffer: str, found: re.Match[str]) -> int | None:
    """Where scanning goes on after a quote or a comment; None when its end is not in the buffer yet."""
    mark = found.group()
    if mark in _QUOTE_END:
        end = _QUOTE_END[mark].match(buffer, found.end())
        # A quote at the very end may be the first half of a doubled one.
        return end.end() if end and end.end() < len(buffer) else None
    if mark == "/*":
        close = buffer.find("*/", found.end())
        return close + 2 if close >= 0 else None
    newline = buffer.find("\n", found.end())
    return newline + 1 if newline >= 0 else None


def statements(stream: TextIO) -> Iterator[str]:
    """Every complete statement of the dump, without its closing semicolon."""
    buffer, start, position = "", 0, 0
    while True:
        found = _MARK.search(buffer, position)
        if found is not None and found.group() == ";":
            yield buffer[start:found.start()]
            start = position = found.end()
            continue
        after = _skip_mark(buffer, found) if found is not None else None
        if after is not None:
            position = after
            continue
        position = (found.start() if found is not None else max(start, len(buffer) - 1)) - start
        grown = _more(stream, buffer[start:])
        if grown is None:
            if _strip_comments(buffer[start:]):
                raise DumpError(TRUNCATED)
            return
        buffer, start = grown, 0


def _strip_comments(statement: str) -> str:
    """Drop comments before the first keyword (table banners and version hints)."""
    text = statement.lstrip()
    while text.startswith(("--", "#", "/*")):
        if text.startswith("/*"):
            text = text.partition("*/")[2].lstrip()
        else:
            text = text.partition("\n")[2].lstrip()
    return text


def _unquote(name: str) -> str:
    return name.strip().strip("`").strip()


def _text(raw: str) -> str:
    if "\\" not in raw and "''" not in raw:
        return raw
    return _ESCAPE.sub(lambda m: "'" if m.group(1) is None else _ESCAPED.get(m.group(1), m.group(1)), raw)


def _cell(match: re.Match[str]) -> str | None:
    null, number, text, hexed, truth, _ = match.groups()
    if null:
        return None
    if number is not None:
        return number
    if text is not None:
        return _text(text)
    if truth:
        return "1" if truth.upper() == "TRUE" else "0"
    try:
        return bytes.fromhex(hexed or "").decode("utf-8", errors="replace")
    except ValueError:
        return None


def _rows(statement: str, position: int, columns: list[str], keep: set[str]) -> Iterator[Row]:
    while opened := _ROW_START.match(statement, position):
        position = opened.end()
        cells: list[str | None] = []
        while True:
            value = _VALUE.match(statement, position)
            if value is None:
                raise DumpError("ساختار دستورهای INSERT این فایل خوانده نشد؛ فایل ناقص یا دست‌کاری شده است.")
            cells.append(_cell(value))
            position = value.end()
            if value.group(6) == ")":
                break
        if len(cells) != len(columns):
            raise DumpError("تعداد ستون‌های یک ردیف با ساختار جدول یکی نیست؛ فایل ناقص است.")
        yield {name: cell for name, cell in zip(columns, cells, strict=True) if name in keep}
    if statement[position:].strip():
        raise DumpError(TRUNCATED)


def _insert_rows(statement: str, wanted: Mapping[str, set[str]], order: dict[str, list[str]]) -> tuple[str, Iterator[Row]] | None:
    head = _INSERT.match(statement)
    if head is None:
        return None
    table = _unquote(head.group(1)).lower()
    if table not in wanted:
        return None
    named = head.group(2)
    columns = [_unquote(part) for part in named[1:-1].split(",")] if named else order.get(table, [])
    if not columns:
        raise DumpError("ساختار یکی از جدول‌ها در فایل نیست؛ بکاپ کامل (ساختار و داده) بگیرید.")
    return table, _rows(statement, head.end(), columns, wanted[table])


def read_tables(stream: TextIO, wanted: Mapping[str, set[str]]) -> Tables:
    """The rows of the ``wanted`` tables (lower-case name -> columns to keep); a table the dump lacks is absent."""
    tables: Tables = {}
    order: dict[str, list[str]] = {}
    total = 0
    for raw in statements(stream):
        statement = _strip_comments(raw)
        created = _CREATE.match(statement)
        if created is not None:
            table = _unquote(created.group(1)).lower()
            if table in wanted:
                body = statement[created.end():]
                order[table] = [m.group(1) for line in body.splitlines() if (m := _COLUMN_LINE.match(line))]
                tables.setdefault(table, [])
            continue
        parsed = _insert_rows(statement, wanted, order)
        if parsed is None:
            continue
        table, rows = parsed
        target = tables.setdefault(table, [])
        before = len(target)
        target.extend(rows)
        total += len(target) - before
        if total > MAX_ROWS:
            raise DumpError("تعداد ردیف‌های این بکاپ بیش از حد مجاز است.")
    return tables
