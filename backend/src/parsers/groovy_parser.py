"""Groovy parser, Gradle build scripts included.

Top-level statements of a script have no enclosing method, so such a file gets one function
component named ``<script>`` that spans it and is the origin of those calls.

The grammar reads an untyped parameter as an error node, and a command without parentheses
followed by a string (``println "x"`` inside a method) as two statements.
"""

from pathlib import Path
from typing import Any, List, Optional

from ..core.models import (
    Component,
    ComponentAttributes,
    ComponentType,
    Parameter,
    Visibility,
)
from .base_parser import BaseLanguageParser

_TYPE_DECLARATIONS = {
    "class_declaration": ComponentType.CLASS,
    "interface_declaration": ComponentType.INTERFACE,
    "enum_declaration": ComponentType.ENUM,
}
_CALLABLE_DECLARATIONS = {
    "method_declaration": ComponentType.METHOD,
    "constructor_declaration": ComponentType.CONSTRUCTOR,
    "function_definition": ComponentType.FUNCTION,
}
# Top-level nodes that declare something; anything else makes the file a script.
_NOT_SCRIPT_STATEMENTS = frozenset(
    {"package_declaration", "import_declaration", "line_comment", "block_comment"}
    | set(_TYPE_DECLARATIONS)
    | {"function_definition"}
)
SCRIPT_COMPONENT_NAME = "<script>"


class GroovyParser(BaseLanguageParser):
    """Parses Groovy classes and scripts."""

    def get_call_node_types(self) -> List[str]:
        return ["method_invocation", "juxt_function_call", "object_creation_expression"]

    def get_function_node_types(self) -> List[str]:
        return list(_CALLABLE_DECLARATIONS)

    def extract_call_name(self, function_node: Any) -> Optional[str]:
        """The called name, read from the call node that owns ``function_node``."""
        call = function_node.parent
        if call is None:
            return None
        if call.type == "object_creation_expression":
            return self._type_name(call)
        if call.type not in ("method_invocation", "juxt_function_call"):
            return None
        name_node = call.child_by_field_name("name")
        if name_node is None:
            return None
        name = self._get_node_text_simple(name_node)
        receiver = call.child_by_field_name("object")
        if receiver is None or receiver.type == "this":
            return name
        if receiver.type == "object_creation_expression":
            return f"{self._type_name(receiver)}.{name}"
        return f"{self._get_node_text_simple(receiver)}.{name}"

    def _type_name(self, creation: Any) -> Optional[str]:
        type_node = creation.child_by_field_name("type")
        if type_node is None:
            return None
        return self._get_node_text_simple(type_node).split("<")[0].split(".")[-1]

    def extract_components(
        self, root_node: Any, source_code: bytes, file_path: Path
    ) -> List[Component]:
        components: List[Component] = []

        def visit(node: Any, parent_id: Optional[str]) -> None:
            child_parent_id = parent_id
            component_type = _TYPE_DECLARATIONS.get(node.type) or _CALLABLE_DECLARATIONS.get(
                node.type
            )
            if component_type:
                component = self._declared_component(node, component_type, file_path, parent_id)
                if component:
                    components.append(component)
                    child_parent_id = component.id
            for child in node.children:
                visit(child, child_parent_id)

        visit(root_node, None)
        if self._is_script(root_node, file_path):
            components.append(self._script_component(root_node, source_code, file_path))
        return components

    def extract_function_parameters(
        self, function_node: Any, source_lines: List[str]
    ) -> List[Parameter]:
        parameter_list = function_node.child_by_field_name("parameters")
        if parameter_list is None:
            return []
        parameters: List[Parameter] = []
        for parameter in parameter_list.named_children:
            if parameter.type == "ERROR":
                # Untyped parameters: the grammar keeps each name as a type identifier.
                parameters.extend(
                    Parameter(name=self._get_node_text_simple(name), required=True)
                    for name in parameter.named_children
                )
                continue
            name = parameter.child_by_field_name("name")
            if name is None:
                continue
            type_node = parameter.child_by_field_name("type")
            parameters.append(
                Parameter(
                    name=self._get_node_text_simple(name),
                    type_hint=self._get_node_text_simple(type_node) if type_node else None,
                    required=True,
                )
            )
        return parameters

    def _is_script(self, root_node: Any, file_path: Path) -> bool:
        return file_path.suffix.lower() == ".gradle" or any(
            child.type not in _NOT_SCRIPT_STATEMENTS for child in root_node.named_children
        )

    def _script_component(self, root_node: Any, source_code: bytes, file_path: Path) -> Component:
        line_count = source_code.count(b"\n") + 1
        component = self._create_component(
            self.make_id(file_path, SCRIPT_COMPONENT_NAME),
            ComponentType.FUNCTION,
            root_node,
            file_path,
            "groovy",
            ComponentAttributes(signature=SCRIPT_COMPONENT_NAME, line_count=line_count),
        )
        component.line_number = 1
        component.end_line_number = line_count
        return component

    def _declared_component(
        self,
        node: Any,
        component_type: ComponentType,
        file_path: Path,
        parent_id: Optional[str],
    ) -> Optional[Component]:
        name_node = node.child_by_field_name("name")
        if name_node is None:
            return None
        modifiers = self._modifiers(node)
        attributes = ComponentAttributes(
            signature=self._first_line_signature(node),
            parameters=self.extract_function_parameters(node, []),
            visibility=self._visibility(modifiers),
            line_count=node.end_point[0] - node.start_point[0] + 1,
            is_static="static" in modifiers,
            is_abstract="abstract" in modifiers,
            is_final="final" in modifiers,
        )
        return self._create_component(
            self.make_id(file_path, self._get_node_text_simple(name_node), parent_id),
            component_type,
            node,
            file_path,
            "groovy",
            attributes,
            parent_id,
        )

    def _modifiers(self, node: Any) -> List[str]:
        for child in node.children:
            if child.type == "modifiers":
                return self._get_node_text_simple(child).split()
        return []

    def _visibility(self, modifiers: List[str]) -> Visibility:
        # Groovy members are public unless they say otherwise.
        if "private" in modifiers:
            return Visibility.PRIVATE
        if "protected" in modifiers:
            return Visibility.PROTECTED
        return Visibility.PUBLIC
