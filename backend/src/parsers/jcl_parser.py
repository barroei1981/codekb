"""JCL parser: jobs, procedures, steps and DD statements, and the members they name."""

import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..core.component_ids import discriminator_sep
from ..core.logging_utils import get_logger
from ..core.models import (
    Component,
    ComponentAttributes,
    ComponentType,
    ParseDiagnostic,
    ParseDiagnosticKind,
)
from .base_parser import SourceReference, TextLanguageParser, TextParseOutput
from .jcl_reader import JclStatement, parse_operands, read_statements

logger = get_logger(__name__)

_NAME = re.compile(r"[A-Z@#$][A-Z0-9@#$]{0,7}")
_SYMBOL = re.compile(r"&([A-Z@#$][A-Z0-9@#$]{0,7})\.?")
_MAX_SIGNATURE = 512


def _is_dd_name(name: str) -> bool:
    """A DD name, or ``STEP.DD`` overriding a procedure step's."""
    return all(_NAME.fullmatch(part) for part in name.split(".", 1))


def _dd_text(operands: str) -> str:
    positional, keywords = parse_operands(operands)
    shown = [f"{key}={keywords[key]}" for key in ("DSN", "DISP") if key in keywords]
    if "DSN" not in keywords:
        first = positional[0] if positional else operands.split(",", 1)[0]
        shown = [first, *(item for item in shown if item != first)]
    return ",".join(shown)


def _literal_symbols(statements: List[JclStatement]) -> Dict[str, str]:
    """The symbolic parameters the member gives exactly one literal value."""
    values: Dict[str, set[str]] = {}
    for statement in statements:
        if statement.operation in ("SET", "PROC"):
            for name, value in parse_operands(statement.operands)[1].items():
                values.setdefault(name, set()).add(value.strip("'"))
    return {
        name: value
        for name, found in values.items()
        if len(found) == 1 and "&" not in (value := next(iter(found)))
    }


class _Member:
    """The components and references of one member, built statement by statement."""

    def __init__(
        self, parser: "JclParser", file_path: Path, statements: List[JclStatement], last_line: int
    ) -> None:
        self._parser = parser
        self._file_path = file_path
        self._last_line = last_line
        self._symbols = _literal_symbols(statements)
        self._job: Optional[Component] = None
        self._procedure: Optional[Component] = None
        self._include_member: Optional[Component] = None
        self._step: Optional[Component] = None
        self._dd: Optional[Component] = None
        self._step_counts: Counter[str] = Counter()
        self._function_ids: Counter[str] = Counter()
        self._jcllib: Dict[str, str] = {}
        self.components: List[Component] = []
        self.references: List[SourceReference] = []

        operations = [statement.operation for statement in statements]
        if statements and "JOB" not in operations:
            stem = file_path.stem.upper()
            if operations[0] == "PROC":
                self._procedure = self._open_procedure(statements[0], statements[0].name or stem)
                statements = statements[1:]
            else:
                self._include_member = self._add(
                    stem, ComponentType.FUNCTION, "jcl_include", f"INCLUDE {stem}", 1, None
                )
                self._include_member.end_line_number = last_line
        for statement in statements:
            self._read(statement)
        self._close(self._step, self._procedure, self._job, at=last_line)

    def _read(self, statement: JclStatement) -> None:
        previous_dd, self._dd = self._dd, None
        ended = statement.first_line - 1
        if statement.kind == "job":
            self._close(self._step, self._procedure, self._job, at=ended)
            self._step = self._procedure = None
            self._jcllib = {}
            name = self._valid(statement, statement.name, self._file_path.stem.upper())
            signature = f"{name} JOB {statement.operands}"
            self._job = self._add(
                name, ComponentType.FUNCTION, "jcl_job", signature, statement.first_line, None
            )
        elif statement.kind == "null":
            self._close(self._step, self._procedure, self._job, at=ended)
            self._step = self._procedure = self._job = None
        elif statement.kind == "proc":
            self._close(self._step, at=ended)
            self._step = None
            name = self._valid(statement, statement.name, self._file_path.stem.upper())
            self._procedure = self._open_procedure(statement, name)
        elif statement.kind == "pend":
            self._close(self._step, at=ended)
            self._close(self._procedure, at=statement.last_line)
            self._step = self._procedure = None
        elif statement.kind == "exec":
            self._close(self._step, at=ended)
            self._step = self._exec(statement)
        elif statement.kind == "dd":
            self._dd = self._data_definition(statement, previous_dd)
        elif statement.kind == "jcllib":
            self._library_order(statement)
        elif statement.kind == "include":
            self._include(statement)

    def _close(self, *components: Optional[Component], at: int) -> None:
        for component in components:
            if component is not None:
                component.end_line_number = max(at, component.line_number)
                component.attributes.line_count = (
                    component.end_line_number - component.line_number + 1
                )

    @property
    def _container(self) -> Optional[Component]:
        """The procedure, job or include member a statement outside a step belongs to."""
        return self._procedure or self._job or self._include_member

    def _add(
        self,
        name: str,
        component_type: ComponentType,
        decorator: Optional[str],
        signature: str,
        line: int,
        parent: Optional[Component],
    ) -> Component:
        component_id = self._parser.make_id(
            self._file_path, name, parent_local_id=parent.id if parent else None
        )
        # A repeated name is legal JCL, also for a step and a procedure of one job: each
        # keeps its own id and children. Repeated DD names are merged by the catalog.
        if component_type is ComponentType.FUNCTION:
            self._function_ids[component_id] += 1
            if (repeat := self._function_ids[component_id]) > 1:
                component_id = f"{component_id}{discriminator_sep('jcl')}{repeat}"
        component = Component(
            id=component_id,
            type=component_type,
            file_path=self._file_path,
            line_number=line,
            end_line_number=line,
            language="jcl",
            attributes=ComponentAttributes(
                signature=signature[:_MAX_SIGNATURE],
                decorators=[decorator] if decorator else [],
                line_count=1,
            ),
            parent_component=parent.id if parent else None,
        )
        self.components.append(component)
        return component

    def _open_procedure(self, statement: JclStatement, name: str) -> Component:
        signature = f"{name} PROC {statement.operands}".rstrip()
        return self._add(
            name, ComponentType.FUNCTION, "jcl_proc", signature, statement.first_line, self._job
        )

    def _exec(self, statement: JclStatement) -> Component:
        positional, keywords = parse_operands(statement.operands)
        program = keywords.get("PGM")
        procedure = keywords.get("PROC") or (positional[0] if positional else None)
        parent = self._container
        parent_id = parent.id if parent else ""
        self._step_counts[parent_id] += 1
        ordinal_name = f"STEP#{self._step_counts[parent_id]}"
        name = self._valid(statement, statement.name, ordinal_name)
        target = f"PGM={program}" if program else f"PROC={procedure}" if procedure else ""
        step = self._add(
            name,
            ComponentType.FUNCTION,
            "jcl_step",
            f"{name} EXEC {target}".rstrip(),
            statement.first_line,
            parent,
        )
        if program:
            self._reference(step, "exec_pgm", program, statement, {})
        elif procedure:
            self._reference(step, "exec_proc", procedure, statement, self._jcllib)
        return step

    def _data_definition(
        self, statement: JclStatement, previous: Optional[Component]
    ) -> Optional[Component]:
        if not statement.name:
            if previous is None:
                return None
            previous.attributes.signature = (
                f"{previous.attributes.signature} + {_dd_text(statement.operands)}"
            )[:_MAX_SIGNATURE]
            self._close(previous, at=statement.last_line)
            return previous
        if not _is_dd_name(statement.name):
            self._refuse(statement)
            return None
        signature = f"{statement.name} DD {_dd_text(statement.operands)}".rstrip()
        definition = self._add(
            statement.name,
            ComponentType.VARIABLE,
            None,
            signature,
            statement.first_line,
            self._step or self._container,
        )
        self._close(definition, at=statement.last_line)
        return definition

    def _library_order(self, statement: JclStatement) -> None:
        order = parse_operands(statement.operands)[1].get("ORDER")
        if order and self._job is not None:
            self._jcllib = {"jcllib": order}
            self._job.attributes.signature = (
                f"{self._job.attributes.signature} JCLLIB ORDER={order}"
            )[:_MAX_SIGNATURE]

    def _include(self, statement: JclStatement) -> None:
        member = parse_operands(statement.operands)[1].get("MEMBER")
        if member and self._container is not None:
            self._reference(self._container, "include", member, statement, self._jcllib)

    def _reference(
        self,
        source: Component,
        kind: str,
        written: str,
        statement: JclStatement,
        detail: Dict[str, str],
    ) -> None:
        unresolved = None
        target = _SYMBOL.sub(
            lambda symbol: self._symbols.get(symbol[1], symbol[0]), written.strip("'")
        )
        if target.startswith("*."):
            unresolved = "referback"
        elif "&" in target:
            unresolved = "symbolic"
        elif not _NAME.fullmatch(target):
            self._refuse(statement)
            return
        reference_detail: Dict[str, Any] = dict(detail)
        if unresolved:
            reference_detail.update(unresolved_reason=unresolved, as_written=written)
            target = ""
        self.references.append(
            SourceReference(
                source_id=source.id.rsplit(".", 1)[-1],
                target=target,
                line=statement.first_line,
                kind=kind,
                detail=reference_detail or None,
                source=source,
            )
        )

    def _valid(self, statement: JclStatement, name: str, fallback: str) -> str:
        """``name`` when it is a JCL name, else ``fallback``; a wrong name is reported."""
        if _NAME.fullmatch(name):
            return name
        if name:
            self._refuse(statement)
        return fallback

    def _refuse(self, statement: JclStatement) -> None:
        self._parser.report_untrusted_name(self._file_path, statement.first_line)


class JclParser(TextLanguageParser):
    """Parses JCL jobs, cataloged procedures and include members."""

    def __init__(self) -> None:
        self._diagnostics: List[ParseDiagnostic] = []

    def parse_source(self, source_code: bytes, file_path: Path) -> TextParseOutput:
        text = source_code.decode("utf-8", errors="replace")
        statements, errors = read_statements(text)
        if not statements:
            errors = [*errors, "no JCL statement"]
        member = _Member(self, file_path, statements, len(text.splitlines()))
        kinds = Counter(
            decorator
            for component in member.components
            for decorator in component.attributes.decorators
        )
        logger.debug("JCL member %s: %s", file_path, dict(kinds))
        if errors:
            relative = file_path.relative_to(self._root) if self._root else file_path.name
            logger.warning("JCL member with parse errors: %s", relative)
        return TextParseOutput(member.components, member.references, errors)

    def report_untrusted_name(self, file_path: Path, line: int) -> None:
        self._diagnostics.append(
            ParseDiagnostic(
                file_path=file_path,
                kind=ParseDiagnosticKind.UNTRUSTED_NAME,
                line=line,
                column=0,
                byte_offset=0,
                detail="not a JCL name",
            )
        )

    def drain_parse_diagnostics(self) -> List[ParseDiagnostic]:
        diagnostics, self._diagnostics = self._diagnostics, []
        return diagnostics
