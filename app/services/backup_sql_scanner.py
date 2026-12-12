"""Follow a SQL script the way psql reads it, to find every place psql would run a meta-command.

psql runs a backslash command wherever its own lexer is outside quotes and comments, also in the
middle of a line (``SELECT 1; \\! id``), and it treats input as COPY data only after it has sent a
``COPY ... FROM stdin`` statement. A restore through a psql without ``\\restrict`` relies on this
scanner instead: it tracks the same quoting states as psql, refuses a backslash outside them, and
accepts COPY data only after a ``COPY ... FROM stdin;`` statement that stands alone on its line.

Where psql versions or settings could read the same bytes in two ways, the scanner refuses the
script rather than guess. pg_dump never writes any of those forms:

* ``\\'`` inside a plain string literal (its meaning depends on ``standard_conforming_strings``);
* an ``E'...'`` string right after a digit, ``.`` or ``$`` (older psql splits those tokens differently);
* a psql variable reference such as ``:name`` (psql would re-read the variable's value);
* ``BEGIN`` in the body of ``CREATE FUNCTION``/``CREATE PROCEDURE`` (psql 14 and later track
  ``BEGIN ATOMIC`` blocks, older versions do not, so they disagree on where the statement ends).
"""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass, field


class HostileDumpError(ValueError):
    """The dump carries a psql meta-command, or a form psql could read two ways."""


class _Mode(enum.Enum):
    NORMAL = "normal"
    PLAIN_STRING = "plain_string"
    ESCAPE_STRING = "escape_string"
    QUOTED_IDENTIFIER = "quoted_identifier"
    DOLLAR_QUOTE = "dollar_quote"
    BLOCK_COMMENT = "block_comment"


_IDENT_START = rb"A-Za-z_\x80-\xff"
_IDENT_CONT = rb"A-Za-z0-9_$\x80-\xff"
_DOLLAR_TAG_CONT = rb"A-Za-z0-9_\x80-\xff"
_NORMAL_TOKEN = re.compile(
    rb"(?P<space>\s+)"
    rb"|(?P<line_comment>--[^\n]*)"
    rb"|(?P<block_comment>/\*)"
    rb"|(?P<word>[" + _IDENT_START + rb"][" + _IDENT_CONT + rb"]*)"
    # psql reads digits followed by identifier characters as one token (or as a number and an
    # identifier); either way no quote starts inside it.
    rb"|(?P<number>[0-9]+(?:[" + _IDENT_START + rb"][" + _IDENT_CONT + rb"]*)?)"
    rb"|(?P<dollar_quote>\$(?:[" + _IDENT_START + rb"][" + _DOLLAR_TAG_CONT + rb"]*)?\$)"
    rb"|(?P<parameter>\$[0-9]+)"
    rb"|(?P<cast>::|:=)"
    rb"|(?P<variable>:[" + _IDENT_START + rb"'\"{])"
    rb"|(?P<plain_string>')"
    rb"|(?P<quoted_identifier>\")"
    rb"|(?P<backslash>\\)"
    rb"|(?P<semicolon>;)"
    rb"|(?P<open_paren>\()"
    rb"|(?P<close_paren>\))"
    rb"|(?P<other>.)",
    re.DOTALL,
)
_PLAIN_STRING_STOP = re.compile(rb"[\\']")
_ESCAPE_STRING_STOP = re.compile(rb"[\\']")
_COMMENT_MARK = re.compile(rb"/\*|\*/")
_COPY_FROM_STDIN = re.compile(rb"^COPY\s.+\sFROM\s+stdin;\s*$", re.IGNORECASE)
_E_STRING_UNSAFE_BEFORE = frozenset(b"0123456789.$")
_ROUTINE_WORDS = (b"function", b"procedure")
_COMMENT_TOKENS = frozenset({"space", "line_comment", "block_comment"})


@dataclass(slots=True)
class _Statement:
    """What psql has collected of the statement it has not sent yet."""

    has_content: bool = False
    paren_depth: int = 0
    reads_stdin: bool = False
    leading_words: list[bytes] = field(default_factory=list)

    def note_word(self, word: bytes) -> None:
        if len(self.leading_words) < 4:
            self.leading_words.append(word)
        if word == b"stdin":
            self.reads_stdin = True
        if word == b"begin" and self.paren_depth == 0 and self._defines_routine():
            raise HostileDumpError("BEGIN block in a routine body")

    def _defines_routine(self) -> bool:
        words = self.leading_words
        if len(words) < 2 or words[0] != b"create":
            return False
        if words[1] in _ROUTINE_WORDS:
            return True
        return words[1:3] == [b"or", b"replace"] and len(words) > 3 and words[3] in _ROUTINE_WORDS


class PsqlScriptScanner:
    """Feed it every line psql receives; it raises before a line psql would run a command from."""

    def __init__(self) -> None:
        self._mode = _Mode.NORMAL
        self._dollar_tag = b""
        self._comment_depth = 0
        self._statement = _Statement()
        self._copy_statement_end: int | None = None

    @property
    def at_statement_start(self) -> bool:
        """True between statements: psql's lexer is outside every quote and holds no pending text."""
        return self._mode is _Mode.NORMAL and not self._statement.has_content

    def feed(self, line: bytes) -> bool:
        """Scan one line; True when it is a ``COPY ... FROM stdin;`` statement, so COPY data follows."""
        started_clean = self.at_statement_start
        self._copy_statement_end = None
        pos = 0
        while pos < len(line) and self._copy_statement_end is None:
            pos = self._step(line, pos)
        if self._copy_statement_end is None:
            return False
        rest = line[self._copy_statement_end:]
        if not started_clean or rest.strip() or not _COPY_FROM_STDIN.match(line.lstrip()):
            raise HostileDumpError("COPY FROM stdin that does not stand alone on its line")
        return True

    def finish(self) -> None:
        """Refuse a script that ends inside a quote, a comment or an unfinished statement."""
        if not self.at_statement_start:
            raise HostileDumpError("the dump ends inside an unfinished statement")

    def _step(self, line: bytes, pos: int) -> int:
        if self._mode is _Mode.NORMAL:
            return self._scan_normal(line, pos)
        if self._mode is _Mode.PLAIN_STRING:
            return self._scan_plain_string(line, pos)
        if self._mode is _Mode.ESCAPE_STRING:
            return self._scan_escape_string(line, pos)
        if self._mode is _Mode.QUOTED_IDENTIFIER:
            return self._scan_quoted_identifier(line, pos)
        if self._mode is _Mode.DOLLAR_QUOTE:
            return self._scan_dollar_quote(line, pos)
        return self._scan_block_comment(line, pos)

    def _scan_normal(self, line: bytes, pos: int) -> int:
        match = _NORMAL_TOKEN.match(line, pos)
        if match is None or match.lastgroup is None:  # unreachable: the last branch matches any byte
            raise HostileDumpError("unreadable SQL")
        kind, end = match.lastgroup, match.end()
        if kind not in _COMMENT_TOKENS:
            self._statement.has_content = True
        handler = _NORMAL_HANDLERS.get(kind)
        return handler(self, line, match.start(), end) if handler else end

    def _on_block_comment(self, line: bytes, start: int, end: int) -> int:
        self._mode, self._comment_depth = _Mode.BLOCK_COMMENT, 1
        return end

    def _on_word(self, line: bytes, start: int, end: int) -> int:
        word = line[start:end].lower()
        if word == b"e" and line[end:end + 1] == b"'":
            if start > 0 and line[start - 1] in _E_STRING_UNSAFE_BEFORE:
                raise HostileDumpError("ambiguous escape string prefix")
            self._mode = _Mode.ESCAPE_STRING
            return end + 1
        self._statement.note_word(word)
        return end

    def _on_dollar_quote(self, line: bytes, start: int, end: int) -> int:
        self._mode, self._dollar_tag = _Mode.DOLLAR_QUOTE, line[start:end]
        return end

    def _on_variable(self, line: bytes, start: int, end: int) -> int:
        raise HostileDumpError("psql variable reference")

    def _on_plain_string(self, line: bytes, start: int, end: int) -> int:
        self._mode = _Mode.PLAIN_STRING
        return end

    def _on_quoted_identifier(self, line: bytes, start: int, end: int) -> int:
        self._mode = _Mode.QUOTED_IDENTIFIER
        return end

    def _on_backslash(self, line: bytes, start: int, end: int) -> int:
        raise HostileDumpError("psql meta-command outside COPY data")

    def _on_semicolon(self, line: bytes, start: int, end: int) -> int:
        statement = self._statement
        if statement.reads_stdin:
            # psql sends COPY ... FROM stdin here at the latest; anything but the plain one-line
            # form is refused in feed(), so the scanner and psql never disagree on COPY data.
            self._copy_statement_end = end
            self._statement = _Statement()
        elif statement.paren_depth == 0:
            self._statement = _Statement()
        return end

    def _on_open_paren(self, line: bytes, start: int, end: int) -> int:
        self._statement.paren_depth += 1
        return end

    def _on_close_paren(self, line: bytes, start: int, end: int) -> int:
        if self._statement.paren_depth > 0:
            self._statement.paren_depth -= 1
        return end

    def _scan_plain_string(self, line: bytes, pos: int) -> int:
        match = _PLAIN_STRING_STOP.search(line, pos)
        if match is None:
            return len(line)
        at = match.start()
        if line[at:at + 1] == b"\\":
            if line[at + 1:at + 2] == b"'":
                raise HostileDumpError("backslash before a quote in a plain string")
            return at + 1
        if line[at + 1:at + 2] == b"'":
            return at + 2
        self._mode = _Mode.NORMAL
        return at + 1

    def _scan_escape_string(self, line: bytes, pos: int) -> int:
        match = _ESCAPE_STRING_STOP.search(line, pos)
        if match is None:
            return len(line)
        at = match.start()
        if line[at:at + 1] == b"\\":
            if at + 1 >= len(line):
                raise HostileDumpError("escape string backslash at the end of the input")
            return at + 2
        if line[at + 1:at + 2] == b"'":
            return at + 2
        self._mode = _Mode.NORMAL
        return at + 1

    def _scan_quoted_identifier(self, line: bytes, pos: int) -> int:
        at = line.find(b'"', pos)
        if at < 0:
            return len(line)
        if line[at + 1:at + 2] == b'"':
            return at + 2
        self._mode = _Mode.NORMAL
        return at + 1

    def _scan_dollar_quote(self, line: bytes, pos: int) -> int:
        at = line.find(self._dollar_tag, pos)
        if at < 0:
            return len(line)
        self._mode = _Mode.NORMAL
        return at + len(self._dollar_tag)

    def _scan_block_comment(self, line: bytes, pos: int) -> int:
        match = _COMMENT_MARK.search(line, pos)
        if match is None:
            return len(line)
        if match.group() == b"/*":
            self._comment_depth += 1
        else:
            self._comment_depth -= 1
            if self._comment_depth == 0:
                self._mode = _Mode.NORMAL
        return match.end()


_NORMAL_HANDLERS = {
    "block_comment": PsqlScriptScanner._on_block_comment,
    "word": PsqlScriptScanner._on_word,
    "dollar_quote": PsqlScriptScanner._on_dollar_quote,
    "variable": PsqlScriptScanner._on_variable,
    "plain_string": PsqlScriptScanner._on_plain_string,
    "quoted_identifier": PsqlScriptScanner._on_quoted_identifier,
    "backslash": PsqlScriptScanner._on_backslash,
    "semicolon": PsqlScriptScanner._on_semicolon,
    "open_paren": PsqlScriptScanner._on_open_paren,
    "close_paren": PsqlScriptScanner._on_close_paren,
}
