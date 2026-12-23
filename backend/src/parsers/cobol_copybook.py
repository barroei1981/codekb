"""COBOL copybooks: fragments a program copies, read with the grammar behind a synthetic header."""

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, List, Literal, NamedTuple

from ..core.models import Component, ComponentType

if TYPE_CHECKING:
    from .cobol_parser import CobolParser

_DIVISION_HEADER = re.compile(rb"\b(IDENTIFICATION|ID)\s+DIVISION\b", re.IGNORECASE)
_DATA_LEVEL = re.compile(rb"(0?[1-9]|[1-4][0-9]|66|77|88)\b")
_PROGRAM_LINES = [b"IDENTIFICATION DIVISION.", b"PROGRAM-ID. CPYWRAP."]
_HEADERS = {
    "data": [*_PROGRAM_LINES, b"DATA DIVISION.", b"WORKING-STORAGE SECTION."],
    "procedure": [*_PROGRAM_LINES, b"PROCEDURE DIVISION."],
}
_CLAUSES = ("picture_clause", "occurs_clause", "redefines_clause")


class WrappedFragment(NamedTuple):
    """A copybook behind its header; rows below ``header_lines`` belong to the header."""

    source: bytes
    header_lines: int
    kind: Literal["data", "procedure"]


def _code_lines(source: bytes) -> List[bytes]:
    """The lines that are not comments, fixed format or free."""
    return [
        line
        for line in source.splitlines()
        if line[6:7] not in (b"*", b"/") and not line.lstrip().startswith(b"*>")
    ]


def is_copybook(source: bytes) -> bool:
    """A file without an IDENTIFICATION DIVISION header is a copybook."""
    return not any(_DIVISION_HEADER.search(line[:72]) for line in _code_lines(source))


def wrap_fragment(source: bytes) -> WrappedFragment:
    """Put the header the first entry calls for ahead of the fragment, in fixed format."""
    first = next(
        (
            code
            for line in _code_lines(source)
            if (code := line[6:72].strip()) and not code.startswith(b">>")
        ),
        b"",
    )
    kind: Literal["data", "procedure"] = "data" if _DATA_LEVEL.match(first) else "procedure"
    header = b"".join(b"       " + line + b"\n" for line in _HEADERS[kind])
    return WrappedFragment(header + source, len(_HEADERS[kind]), kind)


def _data_entries(root: Any, header_lines: int) -> List[Any]:
    """The data description entries of the fragment, in source order."""
    entries = []
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == "data_description":
            if node.start_point[0] >= header_lines:
                entries.append(node)
        else:
            pending.extend(reversed(node.named_children))
    return entries


class _Copybook:
    """The components of one copybook, nested by level number."""

    def __init__(
        self, parser: "CobolParser", file_path: Path, header_lines: int, last_line: int
    ) -> None:
        self._parser = parser
        self._file_path = file_path
        self._header_lines = header_lines
        member = file_path.stem.upper()
        self.member = parser.cobol_component(
            parser.make_id(file_path, member),
            ComponentType.FUNCTION,
            file_path,
            (1, max(last_line, 1)),
            f"COPYBOOK {member}",
            ["copybook"],
            None,
        )
        self.components = [self.member]
        self._open: List[tuple[int, Component]] = []
        self._record: Component = self.member
        self._field: Component = self.member
        self._fillers: dict[str, int] = {}

    def add(self, entry: Any) -> None:
        clauses = {node.type: node for node in entry.named_children}
        if "level_number" not in clauses:
            return
        level = int(self._text(clauses["level_number"]))
        if level == 88:
            name = self._name(clauses, self._field)
            if name:
                value = clauses.get("value_clause")
                signature = f"88 {name} {self._text(value)}" if value else f"88 {name}"
                self._child(name, ComponentType.CONSTANT, entry, signature, self._field)
            return
        if level == 66:
            renames = clauses.get("renames_clause")
            name = self._name(clauses, self._record)
            if name and renames is not None:
                attributes = self._record.attributes
                attributes.signature += f" 66 {name} {self._text(renames)}"
                self._extend([self._record], self._line(entry.end_point[0]))
            return
        while self._open and (level in (1, 77) or self._open[-1][0] >= level):
            self._open.pop()
        parent = self._open[-1][1] if self._open else self.member
        name = self._name(clauses, parent)
        if not name:
            return
        parts = [f"{level:02d}", name]
        parts += [self._text(clauses[clause]) for clause in _CLAUSES if clause in clauses]
        component = self._child(name, ComponentType.VARIABLE, entry, " ".join(parts), parent)
        self._open.append((level, component))
        self._field = component
        if level in (1, 77):
            self._record = component

    def _child(
        self,
        name: str,
        component_type: ComponentType,
        entry: Any,
        signature: str,
        parent: Component,
    ) -> Component:
        lines = (self._line(entry.start_point[0]), self._line(entry.end_point[0]))
        component = self._parser.cobol_component(
            self._parser.make_id(self._file_path, name, parent_local_id=parent.id),
            component_type,
            self._file_path,
            lines,
            signature,
            [],
            parent.id,
        )
        self.components.append(component)
        self._extend([open_component for _, open_component in self._open], lines[1])
        if self._open and self._open[0][0] == 1:
            self._open[0][1].type = ComponentType.CLASS
        return component

    def _extend(self, components: List[Component], end_line: int) -> None:
        for component in components:
            component.end_line_number = max(component.end_line_number, end_line)
            component.attributes.line_count = component.end_line_number - component.line_number + 1

    def _name(self, clauses: dict[str, Any], parent: Component) -> str | None:
        node = clauses.get("entry_name")
        text = self._text(node).upper() if node is not None else "FILLER"
        if text != "FILLER":
            return self._parser.valid_name(node, text)
        self._fillers[parent.id] = self._fillers.get(parent.id, 0) + 1
        return f"FILLER#{self._fillers[parent.id]}"

    def _line(self, row: int) -> int:
        """The line of the copybook file that a row of the wrapped source is."""
        return row - self._header_lines + 1

    def _text(self, node: Any) -> str:
        return " ".join(node.text.decode("utf-8", errors="replace").split())


def copybook_components(
    parser: "CobolParser", root: Any, wrapped: WrappedFragment, file_path: Path
) -> List[Component]:
    """The copybook and, when its data entries all parse, its records and fields."""
    last_line = len(wrapped.source.splitlines()) - wrapped.header_lines
    copybook = _Copybook(parser, file_path, wrapped.header_lines, last_line)
    if wrapped.kind == "data" and not root.has_error:
        for entry in _data_entries(root, wrapped.header_lines):
            copybook.add(entry)
    return copybook.components
