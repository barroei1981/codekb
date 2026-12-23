"""Reading JCL cards into logical statements (z/OS MVS JCL Reference).

A statement is a fixed-column card format: columns 73 to 80 hold sequence numbers, a
statement continues over several cards, and in-stream data is not a statement at all.
"""

import re
from typing import NamedTuple

_STATEMENT_COLUMNS = 71
# A continued operand starts in columns 4 to 16; a continued quoted string at column 16.
_FIRST_CONTINUATION_INDEX = 3
_LAST_CONTINUATION_INDEX = 15
_OPERATIONS = frozenset(
    ["JOB", "EXEC", "DD", "PROC", "PEND", "JCLLIB", "INCLUDE", "SET"]
    + ["IF", "THEN", "ELSE", "ENDIF", "OUTPUT"]
)
_KEYWORD = re.compile(r"([A-Z0-9@#$.]+)=(.*)", re.DOTALL)


class JclStatement(NamedTuple):
    """One logical statement; ``kind`` is "null", "unknown" or the lower-cased operation."""

    kind: str
    name: str
    operation: str
    operands: str
    first_line: int
    last_line: int


def _scan_operands(text: str, quoted: bool) -> tuple[str, bool]:
    """The operand field at the start of ``text`` and whether it ends inside quotes."""
    for index, character in enumerate(text):
        if character == "'":
            quoted = not quoted
        elif character == " " and not quoted:
            return text[:index], False
    return text, quoted


def _card(line: str) -> str:
    return line[:_STATEMENT_COLUMNS].rstrip()


class _CardReader:
    def __init__(self, text: str) -> None:
        self._lines = text.splitlines()
        self._index = 0
        self.statements: list[JclStatement] = []
        self.errors: list[str] = []

    def read(self) -> None:
        while self._index < len(self._lines):
            line = self._lines[self._index]
            number = self._index + 1
            self._index += 1
            card = _card(line)
            if card.startswith("//*") or not card:
                continue
            if card.startswith("/*"):
                if card[2:3].strip():
                    self._add("unknown", "", "", card, number, number)
                continue
            if not card.startswith("//"):
                self.errors.append(f"line {number}: not a JCL statement")
                continue
            if not card[2:].strip():
                self._add("null", "", "", "", number, number)
                continue
            self._statement(line, number)

    def _add(self, *fields: object) -> None:
        self.statements.append(JclStatement(*fields))

    def _statement(self, line: str, number: int) -> None:
        body = _card(line)[2:]
        name = "" if body.startswith(" ") else body.split(" ", 1)[0]
        words = body[len(name) :].split(None, 1)
        operation = words[0] if words else ""
        rest = words[1] if len(words) > 1 else ""
        operands, quoted = _scan_operands(rest, False)
        if quoted:
            rest = line[:_STATEMENT_COLUMNS].ljust(_STATEMENT_COLUMNS)[-len(rest) :]
            operands = rest
        operands, last_line = self._continued(operands, quoted, number)
        kind = operation.lower() if operation in _OPERATIONS else "unknown"
        self._add(kind, name, operation, operands, number, last_line)
        if kind == "dd":
            self._skip_instream_data(operands)

    def _continued(self, operands: str, quoted: bool, number: int) -> tuple[str, int]:
        """The operands joined over their continuation cards, and the last card's line."""
        last_line = number
        while quoted or operands.endswith(","):
            while self._index < len(self._lines) and self._lines[self._index].startswith("//*"):
                self._index += 1
            line = self._lines[self._index] if self._index < len(self._lines) else ""
            card = _card(line)
            if not card.startswith("// "):
                self.errors.append(f"line {self._index + 1}: expected a continuation card")
                break
            if quoted:
                text = line[:_STATEMENT_COLUMNS].ljust(_STATEMENT_COLUMNS)
                text = text[_LAST_CONTINUATION_INDEX:]
            else:
                text = card[2:].lstrip()
                start = len(card) - len(text)
                if not _FIRST_CONTINUATION_INDEX <= start <= _LAST_CONTINUATION_INDEX:
                    self.errors.append(
                        f"line {self._index + 1}: a continuation starts in columns 4 to 16"
                    )
                    self._index += 1
                    break
            piece, quoted = _scan_operands(text, quoted)
            operands += piece
            self._index += 1
            last_line = self._index
        return operands, last_line

    def _skip_instream_data(self, operands: str) -> None:
        """Leave the data of ``DD *`` and ``DD DATA`` unread; it is never stored."""
        positional, keywords = parse_operands(operands)
        form = positional[0] if positional else ""
        if form not in ("*", "DATA"):
            return
        delimiter = keywords.get("DLM", "/*").strip("'")
        # A coded delimiter lets the data hold lines starting with "//".
        ends_at_statement = form == "*" and "DLM" not in keywords
        while self._index < len(self._lines):
            line = self._lines[self._index]
            if line.startswith(delimiter):
                self._index += 1
                return
            if ends_at_statement and line.startswith("//"):
                return
            self._index += 1


def read_statements(text: str) -> tuple[list[JclStatement], list[str]]:
    """The member's statements in order, and its parse errors with their lines."""
    reader = _CardReader(text)
    reader.read()
    return reader.statements, reader.errors


def _split_operands(operands: str) -> list[str]:
    """Split at the commas that are outside quotes and parentheses."""
    parts, depth, quoted, start = [], 0, False, 0
    for index, character in enumerate(operands):
        if character == "'":
            quoted = not quoted
        elif quoted:
            continue
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        elif character == "," and depth == 0:
            parts.append(operands[start:index])
            start = index + 1
    parts.append(operands[start:])
    return parts


def parse_operands(operands: str) -> tuple[list[str], dict[str, str]]:
    """The positional and the keyword operands of a statement."""
    positional: list[str] = []
    keywords: dict[str, str] = {}
    for part in _split_operands(operands):
        keyword = _KEYWORD.fullmatch(part)
        if keyword:
            keywords[keyword[1]] = keyword[2]
        elif part:
            positional.append(part)
    return positional, keywords
