"""Finding COPY statements by line, ahead of a grammar that cannot read REPLACING."""

import re
from collections.abc import Sequence
from typing import List, NamedTuple, Optional

from ..core.source_blanking import blank

COBOL_NAME = re.compile(r"[A-Z0-9]([A-Z0-9-]{0,28}[A-Z0-9])?")

_TOKEN = re.compile(
    r"'[^'\n]*'?|\"[^\"\n]*\"?|==.*?==|[A-Za-z0-9_-]+|\.(?=\s|$)|\S", re.DOTALL
)
_FREE_FORMAT = re.compile(rb">>\s*SOURCE\s+(FORMAT\s+)?(IS\s+)?FREE", re.IGNORECASE)


class CopyStatement(NamedTuple):
    """One COPY statement; ``span`` is its byte range and ``replacing`` its clause as written."""

    name: str
    library: Optional[str]
    replacing: Optional[str]
    suppress: bool
    first_line: int
    last_line: int
    span: tuple[int, int]


def is_free_format(source: bytes) -> bool:
    return _FREE_FORMAT.search(source) is not None


def _without_free_comment(line: str) -> str:
    quote = ""
    for index, character in enumerate(line):
        if quote:
            quote = "" if character == quote else quote
        elif character in "'\"":
            quote = character
        elif line.startswith("*>", index):
            return line[:index] + " " * (len(line) - index)
    return line


def _code_view(source: bytes, fixed_format: bool) -> str:
    """The source with everything that is not code blanked; offsets do not move."""
    lines = []
    for line in source.decode("latin-1").splitlines(keepends=True):
        text = line.rstrip("\r\n")
        ending = line[len(text) :]
        if fixed_format:
            if text[6:7] in ("*", "/"):
                text = " " * len(text)
            else:
                # Columns 1 to 7 are the sequence area and indicator, 73 on are ignored.
                text = (" " * 7 + text[7:72])[: len(text)].ljust(len(text))
        lines.append(_without_free_comment(text) + ending)
    return "".join(lines)


def _member_name(token: str) -> Optional[str]:
    name = token.strip("'\"").upper()
    return name if COBOL_NAME.fullmatch(name) else None


def _statement(tokens: Sequence[re.Match], code: str) -> Optional[CopyStatement]:
    """Read the tokens from COPY to its period; None when a name is not a COBOL name."""
    words = [token.group() for token in tokens[1:-1]]
    name = _member_name(words[0]) if words else None
    library = None
    position = 1
    if len(words) > 2 and words[1].upper() in ("OF", "IN"):
        library = _member_name(words[2])
        if library is None:
            return None
        position = 3
    if name is None:
        return None
    upper = [word.upper() for word in words]
    replacing = None
    if "REPLACING" in upper[position:]:
        keyword = tokens[1 + upper.index("REPLACING", position)]
        replacing = " ".join(code[keyword.end() : tokens[-1].start()].split()) or None
    start, end = tokens[0].start(), tokens[-1].end()
    return CopyStatement(
        name=name,
        library=library,
        replacing=replacing,
        suppress="SUPPRESS" in upper[position : position + 1],
        first_line=code.count("\n", 0, start) + 1,
        last_line=code.count("\n", 0, end) + 1,
        span=(start, end),
    )


def find_copy_statements(
    source: bytes, fixed_format: bool
) -> tuple[List[CopyStatement], List[str]]:
    """Every COPY statement of the source, and a diagnostic for each one that cannot be read."""
    code = _code_view(source, fixed_format)
    tokens = _TOKEN.finditer(code)
    statements: List[CopyStatement] = []
    diagnostics: List[str] = []
    for token in tokens:
        if token.group().upper() != "COPY":
            continue
        line = code.count("\n", 0, token.start()) + 1
        found = [token]
        for following in tokens:
            found.append(following)
            if following.group() == ".":
                break
        if found[-1].group() != ".":
            diagnostics.append(f"line {line}: COPY statement without a period")
            break
        statement = _statement(found, code)
        if statement is None:
            diagnostics.append(f"line {line}: COPY names no valid member")
        else:
            statements.append(statement)
    return statements, diagnostics


def blank_copy_statements(source: bytes, statements: Sequence[CopyStatement]) -> bytes:
    """Overwrite each statement with spaces, keeping every line and byte offset."""
    blanked = bytearray(source)
    for statement in statements:
        start, end = statement.span
        blanked[start:end] = blank(source[start:end])
    return bytes(blanked)
