"""COBOL parser: programs, sections and paragraphs, what each PERFORMs and CALLs; copybooks.

The grammar reads fixed-format source only. It has no node that holds the statements of a
section or paragraph, so each one runs from its header to the line before the next header,
and a program's own component covers the lines before its first header.
"""

from pathlib import Path
from typing import Any, List, Optional

from ..core.logging_utils import get_logger
from ..core.models import (
    Component,
    ComponentAttributes,
    ComponentType,
    Parameter,
    ParseDiagnostic,
    ParseDiagnosticKind,
)
from .base_parser import BaseLanguageParser, PreparedSource, SourceReference
from .cobol_copy_prepass import (
    COBOL_NAME,
    CopyStatement,
    blank_copy_statements,
    find_copy_statements,
    is_free_format,
)
from .cobol_copybook import WrappedFragment, copybook_components, is_copybook, wrap_fragment

logger = get_logger(__name__)

_HEADERS = {"section_header": "section", "paragraph_header": "paragraph"}


class CobolParser(BaseLanguageParser):
    """Parses the programs of a COBOL source file."""

    def __init__(self) -> None:
        self._diagnostics: List[ParseDiagnostic] = []
        # Set while the file being read is a copybook, from prepare_source to extraction.
        self._fragment: Optional[WrappedFragment] = None
        self._copies: List[CopyStatement] = []
        self._member_references: List[SourceReference] = []

    def prepare_source(self, source_code: bytes) -> PreparedSource:
        self._copies, errors = find_copy_statements(
            source_code, fixed_format=not is_free_format(source_code)
        )
        blanked = blank_copy_statements(source_code, self._copies)
        self._fragment = wrap_fragment(blanked) if is_copybook(source_code) else None
        if self._fragment is None:
            return PreparedSource(blanked, None, errors)
        return PreparedSource(
            self._fragment.source, None, errors, line_offset=self._fragment.header_lines
        )

    def drain_member_references(self) -> List[SourceReference]:
        references, self._member_references = self._member_references, []
        return references

    def get_call_node_types(self) -> List[str]:
        return ["label", "call_statement"]

    def get_function_node_types(self) -> List[str]:
        """Headers hold no statements, so no node nests inside another component."""
        return []

    def extract_call_name(self, function_node: Any) -> Optional[str]:
        """The procedure a PERFORM names, without its OF or IN qualifier, or the program a
        CALL names with a literal; a CALL through a variable names none.
        """
        label = function_node.parent
        if label is not None and label.type == "call_statement":
            program = label.child_by_field_name("x")
            if program is None or program.type != "string":
                return None
            name = self._get_node_text_simple(program).strip("\"'").upper()
            return name if COBOL_NAME.fullmatch(name) else None
        if label is None or label.parent is None or label.parent.type != "perform_procedure":
            return None
        name = self._get_node_text_simple(function_node.children[0]).upper()
        return name if COBOL_NAME.fullmatch(name) else None

    def extract_components(
        self, root_node: Any, source_code: bytes, file_path: Path
    ) -> List[Component]:
        self._file_path = file_path
        if self._fragment is not None:
            components = copybook_components(self, root_node, self._fragment, file_path)
            # A copy in a copybook is the copybook's, not the record's it stands in.
            enclosing = components[:1]
        else:
            components = enclosing = self._program_components(root_node, file_path)
        self._member_references = self._copy_references(enclosing)
        return components

    def _copy_references(self, components: List[Component]) -> List[SourceReference]:
        """Each COPY, from the innermost component whose lines hold it."""
        references = []
        for copy in self._copies:
            holding = [
                component
                for component in components
                if component.line_number <= copy.first_line <= component.end_line_number
            ] or [
                # A program with no procedure division ends, for the grammar, before a last COPY.
                component
                for component in components
                if component.line_number <= copy.first_line
                and "program" in component.attributes.decorators
            ]
            if not holding:
                continue
            source = max(holding, key=lambda component: component.line_number)
            references.append(
                SourceReference(
                    source_id=source.id.rsplit(".", 1)[-1],
                    target=copy.name,
                    line=copy.first_line,
                    kind="copy",
                    detail={
                        "library": copy.library,
                        "replacing": copy.replacing,
                        "suppress": copy.suppress,
                    },
                    source=source,
                )
            )
        return references

    def extract_function_parameters(
        self, function_node: Any, source_lines: List[str]
    ) -> List[Parameter]:
        return []

    def drain_parse_diagnostics(self) -> List[ParseDiagnostic]:
        diagnostics, self._diagnostics = self._diagnostics, []
        return diagnostics

    def _program_components(self, root: Any, file_path: Path) -> List[Component]:
        """The components of every program, nested ones under the program that contains them.

        The grammar lists a nested program beside its container; END PROGRAM tells them apart.
        """
        programs = [node for node in root.named_children if node.type == "program_definition"]
        ended_names = {name for node in programs for name in self._ended_names(node)}
        containers: List[tuple[str, str]] = []
        components: List[Component] = []
        for node in programs:
            name = self._program_name(node)
            if name is not None:
                parent_id = containers[-1][1] if containers else None
                found = self._components_of(node, name, parent_id, file_path)
                components.extend(found)
                if name in ended_names:
                    containers.append((name, found[0].id))
            for ended in self._ended_names(node):
                if any(open_name == ended for open_name, _ in containers):
                    while containers.pop()[0] != ended:
                        pass
        logger.debug(f"Extracted {len(components)} COBOL components from {file_path}")
        return components

    def _components_of(
        self, program: Any, name: str, parent_id: Optional[str], file_path: Path
    ) -> List[Component]:
        program_id = self.make_id(file_path, name)
        division = next(
            (node for node in program.named_children if node.type == "procedure_division"), None
        )
        if division is None:
            self._report(program, ParseDiagnosticKind.MISSING, "PROCEDURE DIVISION")
        headers = self._headers(division) if division else []
        last_line = headers[0].start_point[0] if headers else program.end_point[0] + 1
        components = [
            self._component(
                program_id, program, last_line, f"PROGRAM-ID. {name}", ["program"], parent_id
            )
        ]

        section_id = None
        for index, header in enumerate(headers):
            kind = _HEADERS[header.type]
            words = self._get_node_text_simple(header).replace(".", " ").split()
            header_name = self.valid_name(header, words[0] if words else "")
            if header_name is None:
                continue
            component_id = self.make_id(file_path, header_name, parent_local_id=program_id)
            following = headers[index + 1 :]
            end_line = following[0].start_point[0] if following else division.end_point[0] + 1
            if kind == "section":
                section_id = component_id
                parent, decorators = program_id, ["section"]
            else:
                parent, decorators = section_id or program_id, []
            signature = f"{kind.upper()} {header_name}"
            components.append(
                self._component(component_id, header, end_line, signature, decorators, parent)
            )
        return components

    def _component(
        self,
        component_id: str,
        node: Any,
        end_line: int,
        signature: str,
        decorators: List[str],
        parent_id: Optional[str],
    ) -> Component:
        """A FUNCTION from the line of ``node`` to ``end_line``, both included."""
        line = node.start_point[0] + 1
        return self.cobol_component(
            component_id,
            ComponentType.FUNCTION,
            self._file_path,
            (line, max(end_line, line)),
            signature,
            decorators,
            parent_id,
        )

    def cobol_component(
        self,
        component_id: str,
        component_type: ComponentType,
        file_path: Path,
        lines: tuple[int, int],
        signature: str,
        decorators: List[str],
        parent_id: Optional[str],
    ) -> Component:
        """A component over ``lines``, the first and the last, both included."""
        return Component(
            id=component_id,
            type=component_type,
            file_path=file_path,
            line_number=lines[0],
            end_line_number=lines[1],
            language="cobol",
            attributes=ComponentAttributes(
                signature=signature,
                line_count=lines[1] - lines[0] + 1,
                decorators=decorators,
            ),
            parent_component=parent_id,
        )

    def _headers(self, division: Any) -> List[Any]:
        """The section and paragraph headers of a procedure division, in source order."""
        headers = []
        pending = [division]
        while pending:
            node = pending.pop()
            if node.type in _HEADERS:
                headers.append(node)
            else:
                pending.extend(reversed(node.named_children))
        return headers

    def _program_name(self, program: Any) -> Optional[str]:
        for division in program.named_children:
            if division.type != "identification_division":
                continue
            for node in division.named_children:
                if node.type == "program_name":
                    text = self._get_node_text_simple(node).strip("\"'")
                    return self.valid_name(node, text)
        return None

    def _ended_names(self, program: Any) -> List[str]:
        return [
            self._get_node_text_simple(node).strip("\"'").upper()
            for end in program.named_children
            if end.type == "end_program"
            for node in end.named_children
            if node.type == "program_name"
        ]

    def valid_name(self, node: Any, text: str) -> Optional[str]:
        """``text`` upper-cased, or None with a diagnostic when it is not a COBOL name."""
        name = text.upper()
        if COBOL_NAME.fullmatch(name):
            return name
        self._report(node, ParseDiagnosticKind.UNTRUSTED_NAME, "not a COBOL name")
        return None

    def _report(self, node: Any, kind: ParseDiagnosticKind, detail: str) -> None:
        self._diagnostics.append(
            ParseDiagnostic(
                file_path=self._file_path,
                kind=kind,
                line=node.start_point[0] + 1,
                column=node.start_point[1],
                byte_offset=node.start_byte,
                detail=detail,
            )
        )
