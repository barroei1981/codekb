"""SQL parser: tables, views, functions, procedures, triggers and what they reference.

Definitions that read or write are FUNCTION components, so the flow analyzer scans them for
references. A statement outside a CREATE has no component and its references are not recorded.
Procedural dialect bodies (PL/pgSQL, T-SQL control flow) are only partly understood by the
grammar.
"""

from pathlib import Path
from typing import Any, List, Optional

from ..core.models import Component, ComponentAttributes, ComponentType, Parameter
from .base_parser import BaseLanguageParser

_QUOTES = '"`[]'
_DEFINITIONS = {
    "create_table": ("TABLE", ComponentType.CLASS),
    "create_view": ("VIEW", ComponentType.FUNCTION),
    "create_materialized_view": ("MATERIALIZED VIEW", ComponentType.FUNCTION),
    "create_function": ("FUNCTION", ComponentType.FUNCTION),
    "create_procedure": ("PROCEDURE", ComponentType.FUNCTION),
    "create_trigger": ("TRIGGER", ComponentType.FUNCTION),
}
# Parents under which an object reference names something that is read or written.
_REFERENCING_PARENTS = frozenset(
    {"relation", "from", "insert", "invocation", "create_trigger"}
)


def normalise_object_name(text: str) -> str:
    """Lowercase ``schema.name`` without quotes or brackets."""
    return ".".join(part.strip().strip(_QUOTES) for part in text.split(".")).lower()


class SqlParser(BaseLanguageParser):
    """Parses the DDL of a SQL script."""

    def get_call_node_types(self) -> List[str]:
        return ["object_reference", "invocation"]

    def get_function_node_types(self) -> List[str]:
        return [
            node_type
            for node_type, (_, component_type) in _DEFINITIONS.items()
            if component_type == ComponentType.FUNCTION
        ]

    def extract_call_name(self, function_node: Any) -> Optional[str]:
        """The referenced object, or ``None`` when the reference only qualifies or names."""
        reference = function_node
        if reference.type != "object_reference":
            reference = function_node.parent
        if reference is None:
            return None
        if reference.type == "invocation":
            reference = reference.named_children[0]
        owner = reference.parent
        if reference.type != "object_reference" or owner is None:
            return None
        if owner.type not in _REFERENCING_PARENTS:
            return None
        if owner.type == "create_trigger" and reference == self._name_node(owner):
            return None
        return normalise_object_name(self._get_node_text_simple(reference)) or None

    def extract_components(
        self, root_node: Any, source_code: bytes, file_path: Path
    ) -> List[Component]:
        components: List[Component] = []
        pending = [root_node]
        while pending:
            node = pending.pop()
            if node.type in _DEFINITIONS:
                component = self._definition_component(node, file_path)
                if component:
                    components.append(component)
                continue
            pending.extend(reversed(node.children))
        return components

    def extract_function_parameters(
        self, function_node: Any, source_lines: List[str]
    ) -> List[Parameter]:
        parameters: List[Parameter] = []
        for argument_list in function_node.named_children:
            if argument_list.type != "function_arguments":
                continue
            for argument in argument_list.named_children:
                parts = argument.named_children
                if len(parts) < 2:
                    continue
                parameters.append(
                    Parameter(
                        name=self._get_node_text_simple(parts[0]),
                        type_hint=self._get_node_text_simple(parts[1]),
                        required=True,
                    )
                )
        return parameters

    def _name_node(self, definition: Any) -> Optional[Any]:
        for child in definition.named_children:
            if child.type == "object_reference":
                return child
        return None

    def _definition_component(self, node: Any, file_path: Path) -> Optional[Component]:
        name_node = self._name_node(node)
        if name_node is None:
            return None
        name = normalise_object_name(self._get_node_text_simple(name_node))
        if not name:
            return None
        kind, component_type = _DEFINITIONS[node.type]
        signature = f"{kind} {name}"
        if node.type == "create_table":
            signature += f"({self._column_count(node)} columns)"
        attributes = ComponentAttributes(
            signature=signature,
            parameters=self.extract_function_parameters(node, []),
            line_count=node.end_point[0] - node.start_point[0] + 1,
            decorators=["trigger"] if node.type == "create_trigger" else [],
        )
        return self._create_component(
            self.make_id(file_path, name), component_type, node, file_path, "sql", attributes
        )

    def _column_count(self, table: Any) -> int:
        return sum(
            column.type == "column_definition"
            for child in table.named_children
            if child.type == "column_definitions"
            for column in child.named_children
        )
