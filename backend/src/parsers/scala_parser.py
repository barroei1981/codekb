"""Scala parser: classes, traits, objects, enums, methods, functions and their calls."""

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

_TYPE_DEFINITIONS = {
    "class_definition": ComponentType.CLASS,
    "trait_definition": ComponentType.INTERFACE,
    "object_definition": ComponentType.CLASS,
    "enum_definition": ComponentType.ENUM,
}
_FUNCTION_DEFINITIONS = ("function_definition", "function_declaration")
_TYPE_BODIES = ("template_body", "enum_body")


class ScalaParser(BaseLanguageParser):
    """Parses Scala 2 and Scala 3 sources."""

    def get_call_node_types(self) -> List[str]:
        return ["call_expression", "instance_expression"]

    def get_function_node_types(self) -> List[str]:
        return list(_FUNCTION_DEFINITIONS)

    def extract_call_name(self, function_node: Any) -> Optional[str]:
        """The called name; ``new A()`` names the class it constructs."""
        # An instance_expression is handed over as its "new" keyword.
        if function_node.type == "new":
            return self._constructed_name(function_node.parent)
        if function_node.type == "generic_function":
            function_node = function_node.child_by_field_name("function")
        if function_node is None:
            return None
        if function_node.type == "identifier":
            return self._get_node_text_simple(function_node)
        if function_node.type != "field_expression":
            return None
        receiver = function_node.child_by_field_name("value")
        member = function_node.child_by_field_name("field")
        if receiver is None or member is None:
            return None
        member_name = self._get_node_text_simple(member)
        receiver_name = self._get_node_text_simple(receiver)
        # ``this.m()`` reaches the same member a bare ``m()`` does.
        return member_name if receiver_name == "this" else f"{receiver_name}.{member_name}"

    def _constructed_name(self, instance_node: Any) -> Optional[str]:
        for child in instance_node.named_children:
            if child.type == "generic_type":
                child = child.child_by_field_name("type")
            if child.type in ("type_identifier", "stable_type_identifier"):
                return self._get_node_text_simple(child).split(".")[-1]
        return None

    def extract_components(
        self, root_node: Any, source_code: bytes, file_path: Path
    ) -> List[Component]:
        components: List[Component] = []

        def visit(node: Any, parent_id: Optional[str], in_type_body: bool) -> None:
            child_parent_id = parent_id
            if node.type in _TYPE_DEFINITIONS:
                component = self._type_component(node, file_path, parent_id)
            elif node.type in _FUNCTION_DEFINITIONS:
                component = self._function_component(node, file_path, parent_id, in_type_body)
                in_type_body = False
            else:
                component = None
            if component:
                components.append(component)
                child_parent_id = component.id
            for child in node.children:
                visit(child, child_parent_id, in_type_body or child.type in _TYPE_BODIES)

        visit(root_node, None, False)
        return components

    def extract_function_parameters(
        self, function_node: Any, source_lines: List[str]
    ) -> List[Parameter]:
        parameters: List[Parameter] = []
        for parameter_list in function_node.children:
            if parameter_list.type != "parameters":
                continue
            for parameter in parameter_list.named_children:
                name = parameter.child_by_field_name("name")
                if name is None:
                    continue
                type_node = parameter.child_by_field_name("type")
                parameters.append(
                    Parameter(
                        name=self._get_node_text_simple(name),
                        type_hint=self._get_node_text_simple(type_node) if type_node else None,
                        required=parameter.child_by_field_name("default_value") is None,
                    )
                )
        return parameters

    def _type_component(
        self, node: Any, file_path: Path, parent_id: Optional[str]
    ) -> Optional[Component]:
        name_node = node.child_by_field_name("name")
        if name_node is None:
            return None
        modifiers = self._modifiers(node)
        attributes = ComponentAttributes(
            signature=self._first_line_signature(node),
            visibility=self._visibility(modifiers),
            line_count=node.end_point[0] - node.start_point[0] + 1,
            decorators=["object"] if node.type == "object_definition" else [],
            is_abstract="abstract" in modifiers,
            is_final="final" in modifiers,
        )
        return self._create_component(
            self.make_id(file_path, self._get_node_text_simple(name_node), parent_id),
            _TYPE_DEFINITIONS[node.type],
            node,
            file_path,
            "scala",
            attributes,
            parent_id,
        )

    def _function_component(
        self, node: Any, file_path: Path, parent_id: Optional[str], in_type_body: bool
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
            is_abstract=node.type == "function_declaration",
            is_final="final" in modifiers,
        )
        return self._create_component(
            self.make_id(file_path, self._get_node_text_simple(name_node), parent_id),
            ComponentType.METHOD if in_type_body else ComponentType.FUNCTION,
            node,
            file_path,
            "scala",
            attributes,
            parent_id,
        )

    def _modifiers(self, node: Any) -> List[str]:
        for child in node.children:
            if child.type == "modifiers":
                return self._get_node_text_simple(child).split()
        return []

    def _visibility(self, modifiers: List[str]) -> Visibility:
        for modifier in modifiers:
            if modifier.startswith("private"):
                return Visibility.PRIVATE
            if modifier.startswith("protected"):
                return Visibility.PROTECTED
        return Visibility.PUBLIC
