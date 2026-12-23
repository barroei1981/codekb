"""Swift parser: classes, structs, enums, extensions, protocols, methods, functions and calls."""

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

# The grammar reads class, struct, enum, actor and extension as one declaration.
_DECLARATION_KEYWORDS = ("class", "struct", "enum", "actor", "extension")
_CALLABLE_DECLARATIONS = (
    "function_declaration",
    "protocol_function_declaration",
    "init_declaration",
)


class SwiftParser(BaseLanguageParser):
    """Parses Swift sources."""

    def get_call_node_types(self) -> List[str]:
        return ["call_expression"]

    def get_function_node_types(self) -> List[str]:
        return ["function_declaration", "init_declaration"]

    def extract_call_name(self, function_node: Any) -> Optional[str]:
        if function_node.type == "simple_identifier":
            return self._member_of_enclosing_type(
                function_node, self._get_node_text_simple(function_node)
            )
        if function_node.type != "navigation_expression":
            return None
        member = function_node.child_by_field_name("suffix")
        if member is None:
            return None
        member_name = self._get_node_text_simple(member).lstrip(".")
        receiver = self._receiver_text(function_node)
        if receiver:
            return f"{receiver}.{member_name}"
        return self._member_of_enclosing_type(function_node, member_name)

    def _member_of_enclosing_type(self, node: Any, name: str) -> str:
        """``Type.name`` when the enclosing type has that method in this file, else ``name``.

        A bare name alone would bind to the first same-named method of any type, such as a
        protocol requirement declared above the class.
        """
        enclosing = node
        while enclosing is not None and enclosing.type != "class_declaration":
            enclosing = enclosing.parent
        if enclosing is None:
            return name
        root = enclosing
        while root.parent is not None:
            root = root.parent
        type_name = self._name(enclosing)
        for declaration in self._descendants(root):
            if declaration.type != "class_declaration" or self._name(declaration) != type_name:
                continue
            body = declaration.child_by_field_name("body")
            if body is not None and any(
                member.type == "function_declaration" and self._name(member) == name
                for member in body.named_children
            ):
                return f"{type_name}.{name}"
        return name

    def _receiver_text(self, navigation_expression: Any) -> Optional[str]:
        """What a member is called on; ``None`` for ``self``, whose members are called bare."""
        target = navigation_expression.child_by_field_name("target")
        if target is None or target.type == "self_expression":
            return None
        return self._get_node_text_simple(target).removeprefix("self.")

    def extract_components(
        self, root_node: Any, source_code: bytes, file_path: Path
    ) -> List[Component]:
        components: List[Component] = []
        declared_types = {
            self._name(node)
            for node in self._descendants(root_node)
            if node.type == "class_declaration" and self._keyword(node) != "extension"
        }

        def visit(node: Any, parent_id: Optional[str], in_type: bool) -> None:
            child_parent_id = parent_id
            component = None
            if node.type in ("class_declaration", "protocol_declaration"):
                name = self._name(node)
                if name:
                    child_parent_id = self.make_id(file_path, name, parent_id)
                    in_type = True
                    # An extension of a type declared here only adds members to it.
                    if self._keyword(node) != "extension" or name not in declared_types:
                        component = self._type_component(node, child_parent_id, file_path, parent_id)
            elif node.type in _CALLABLE_DECLARATIONS:
                component = self._callable_component(node, file_path, parent_id, in_type)
                if component:
                    child_parent_id = component.id
                    in_type = False
            if component:
                components.append(component)
            for child in node.children:
                visit(child, child_parent_id, in_type)

        visit(root_node, None, False)
        return components

    def extract_function_parameters(
        self, function_node: Any, source_lines: List[str]
    ) -> List[Parameter]:
        parameters: List[Parameter] = []
        children = function_node.children
        for index, child in enumerate(children):
            if child.type != "parameter":
                continue
            name = child.child_by_field_name("name")
            if name is None:
                continue
            type_node = child.named_children[-1]
            following = children[index + 1].type if index + 1 < len(children) else ""
            parameters.append(
                Parameter(
                    name=self._get_node_text_simple(name),
                    type_hint=self._get_node_text_simple(type_node),
                    required=following != "=",
                )
            )
        return parameters

    def _descendants(self, root_node: Any) -> List[Any]:
        nodes = [root_node]
        for node in nodes:
            nodes.extend(node.named_children)
        return nodes

    def _keyword(self, node: Any) -> str:
        return next(
            (child.type for child in node.children if child.type in _DECLARATION_KEYWORDS),
            "protocol",
        )

    def _name(self, node: Any) -> Optional[str]:
        name_node = node.child_by_field_name("name")
        return self._get_node_text_simple(name_node) if name_node else None

    def _type_component(
        self, node: Any, component_id: str, file_path: Path, parent_id: Optional[str]
    ) -> Component:
        keyword = self._keyword(node)
        component_type = {
            "protocol": ComponentType.INTERFACE,
            "enum": ComponentType.ENUM,
        }.get(keyword, ComponentType.CLASS)
        modifiers = self._modifiers(node)
        attributes = ComponentAttributes(
            signature=self._first_line_signature(node),
            visibility=self._visibility(modifiers),
            line_count=node.end_point[0] - node.start_point[0] + 1,
            decorators=[keyword] if keyword in ("struct", "enum", "actor", "extension") else [],
            is_final="final" in modifiers,
        )
        return self._create_component(
            component_id, component_type, node, file_path, "swift", attributes, parent_id
        )

    def _callable_component(
        self, node: Any, file_path: Path, parent_id: Optional[str], in_type: bool
    ) -> Optional[Component]:
        if node.type == "init_declaration":
            name, component_type = "init", ComponentType.CONSTRUCTOR
        else:
            name = self._name(node)
            component_type = ComponentType.METHOD if in_type else ComponentType.FUNCTION
        if not name:
            return None
        modifiers = self._modifiers(node)
        attributes = ComponentAttributes(
            signature=self._first_line_signature(node),
            parameters=self.extract_function_parameters(node, []),
            visibility=self._visibility(modifiers),
            line_count=node.end_point[0] - node.start_point[0] + 1,
            is_static="static" in modifiers or "class" in modifiers,
            is_abstract=node.type == "protocol_function_declaration",
            is_final="final" in modifiers,
        )
        return self._create_component(
            self.make_id(file_path, name, parent_id),
            component_type,
            node,
            file_path,
            "swift",
            attributes,
            parent_id,
        )

    def _modifiers(self, node: Any) -> List[str]:
        for child in node.children:
            if child.type == "modifiers":
                return self._get_node_text_simple(child).split()
        return []

    def _visibility(self, modifiers: List[str]) -> Visibility:
        if "private" in modifiers or "fileprivate" in modifiers:
            return Visibility.PRIVATE
        if "public" in modifiers or "open" in modifiers:
            return Visibility.PUBLIC
        # Swift's default access is the module.
        return Visibility.PACKAGE
