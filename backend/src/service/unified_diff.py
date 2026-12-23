"""Which files and line ranges a unified diff changes."""

import codecs
import re
from collections.abc import Iterator
from dataclasses import dataclass, field

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_NO_FILE = "/dev/null"

LineRange = tuple[int, int]


class DiffError(ValueError):
    """The text is not a unified diff that can be read completely."""


@dataclass(frozen=True)
class ChangedBlock:
    """One run of removed and added lines.

    ``old_lines`` is what was removed, numbered as before the change. ``new_lines`` is what was
    added, numbered as after it; for a removal alone it is the line now at that place.
    """

    old_lines: LineRange | None
    new_lines: LineRange
    added: bool


@dataclass
class ChangedFile:
    path: str
    old_path: str | None = None
    blocks: list[ChangedBlock] = field(default_factory=list)
    deleted: bool = False
    binary: bool = False

    @property
    def added_or_changed_lines(self) -> list[LineRange]:
        return [block.new_lines for block in self.blocks if block.added]


def _unquote(path: str) -> str:
    """Git writes a path with unusual characters as a C string of its bytes."""
    if not path.startswith('"'):
        return path
    return codecs.escape_decode(path[1:-1].encode("utf-8"))[0].decode("utf-8", "replace")


def _header_path(line: str, prefix: str) -> str | None:
    path = _unquote(line[4:].split("\t")[0].strip())
    return None if path == _NO_FILE else path.removeprefix(prefix)


def _git_header(line: str) -> ChangedFile:
    old, separator, new = line.removeprefix("diff --git ").rpartition(" b/")
    if not separator:
        old, _, new = line.removeprefix("diff --git ").rpartition(' "b/')
        new = _unquote(f'"{new}')
    return ChangedFile(path=new, old_path=_unquote(old.strip()).removeprefix("a/"))


def _read_hunk(header: re.Match[str], lines: Iterator[str]) -> list[ChangedBlock]:
    old_line, old_left = int(header[1]), int(header[2] or 1)
    new_line, new_left = int(header[3]), int(header[4] or 1)
    # A side with no lines is numbered by the line before the gap.
    old_line += old_left == 0
    new_line += new_left == 0
    blocks: list[ChangedBlock] = []
    removed: list[int] = []
    added: list[int] = []

    def close_block() -> None:
        if not removed and not added:
            return
        blocks.append(
            ChangedBlock(
                (removed[0], removed[-1]) if removed else None,
                (added[0], added[-1]) if added else (new_line, new_line),
                bool(added),
            )
        )
        removed.clear()
        added.clear()

    while old_left or new_left:
        line = next(lines, None)
        if line is None:
            raise DiffError("The diff ends in the middle of a hunk.")
        if line.startswith("\\"):
            continue
        if line.startswith("-") and old_left:
            removed.append(old_line)
            old_line, old_left = old_line + 1, old_left - 1
        elif line.startswith("+") and new_left:
            added.append(new_line)
            new_line, new_left = new_line + 1, new_left - 1
        elif (line.startswith(" ") or not line) and old_left and new_left:
            close_block()
            old_line, old_left = old_line + 1, old_left - 1
            new_line, new_left = new_line + 1, new_left - 1
        else:
            raise DiffError("A hunk does not hold the lines its header announces.")
    close_block()
    return blocks


def parse(diff_text: str) -> list[ChangedFile]:
    """The changed files of a unified diff, git or plain.

    Raises:
        DiffError: If no file can be read from a non-empty text, or a hunk is incomplete.
            A partly read diff would report less impact than the change has.
    """
    files: list[ChangedFile] = []
    current: ChangedFile | None = None
    lines = iter(diff_text.split("\n"))
    old_header: str | None = None
    for raw_line in lines:
        line = raw_line.rstrip("\r")
        if line.startswith("diff --git "):
            current = _git_header(line)
            files.append(current)
        elif line.startswith("--- "):
            old_header = line
        elif line.startswith("+++ ") and old_header is not None:
            old, new = _header_path(old_header, "a/"), _header_path(line, "b/")
            old_header = None
            # A plain diff has no "diff --git" line to open the next file.
            if current is None or current.blocks or current.path not in (old, new):
                current = ChangedFile(path=new or old or "")
                files.append(current)
            current.path = new or old or ""
            current.old_path = old
            current.deleted = new is None
        elif header := _HUNK.match(line):
            if current is None:
                raise DiffError("A hunk comes before any file name.")
            current.blocks.extend(_read_hunk(header, lines))
        elif current is not None and line.startswith("deleted file mode"):
            current.deleted = True
        elif current is not None and line.startswith("rename from "):
            current.old_path = _unquote(line.removeprefix("rename from "))
        elif current is not None and line.startswith("rename to "):
            current.path = _unquote(line.removeprefix("rename to "))
        elif current is not None and line.startswith(("Binary files ", "GIT binary patch")):
            current.binary = True
    if not files and diff_text.strip():
        raise DiffError("No changed file was found in the diff.")
    for changed in files:
        if changed.old_path == changed.path or changed.deleted:
            changed.old_path = None
    return files
