"""Objective-C parser for ``.m`` files: classes, protocols, selector methods, functions, calls.

The ``@interface`` and ``@implementation`` of a class make one CLASS component. A method that
is declared but not implemented in the file is an abstract METHOD.
"""

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ..core.models import Component, ComponentAttributes, ComponentType, Parameter
from .base_parser import BaseLanguageParser

_CLASS_NODES = ("class_interface", "class_implementation")
_CREATING_SELECTORS = ("alloc", "new")


def message_selector(message_expression: Any, get_node_text_fn: Callable[[Any], str]) -> Optional[str]:
    """The selector a message sends, such as ``g:`` or ``initWithName:age:``."""
    parts = []
    children = message_expression.children
    for index, child in enumerate(children):
        if message_expression.field_name_for_child(index) != "method":
            continue
        takes_argument = index + 1 < len(children) and children[index + 1].type == ":"
        parts.append(get_node_text_fn(child) + (":" if takes_argument else ""))
    return "".join(parts) or None


def receiver_class(message_expression: Any, get_node_text_fn: Callable[[Any], str]) -> Optional[str]:
    """The class a message goes to, when the receiver says which.

    That is a capitalised class name, or the result of ``[Foo alloc]`` or ``[Foo new]``.
    """
    receiver = message_expression.child_by_field_name("receiver")
    if receiver is None:
        return None
    if receiver.type == "message_expression":
        if message_selector(receiver, get_node_text_fn) not in _CREATING_SELECTORS:
            return None
        return receiver_class(receiver, get_node_text_fn)
    name = get_node_text_fn(receiver)
    return name if receiver.type == "identifier" and name[:1].isupper() else None


class ObjcParser(BaseLanguageParser):
    """Parses Objective-C implementation files."""

    def get_call_node_types(self) -> List[str]:
        return ["message_expression", "call_expression"]

    def get_function_node_types(self) -> List[str]:
        return ["method_definition", "function_definition"]

    def extract_call_name(self, function_node: Any) -> Optional[str]:
        # A message_expression is handed over as its opening bracket.
        message = function_node.parent
        if message is None or message.type != "message_expression":
            if function_node.type == "identifier":
                return self._get_node_text_simple(function_node)
            return None
        selector = message_selector(message, self._get_node_text_simple)
        if not selector:
            return None
        receiver = message.child_by_field_name("receiver")
        if receiver is not None and self._get_node_text_simple(receiver) == "self":
            return selector
        owner = receiver_class(message, self._get_node_text_simple)
        if owner:
            return f"{owner}.{selector}"
        if receiver is not None and receiver.type == "identifier":
            return f"{self._get_node_text_simple(receiver)}.{selector}"
        return None

    def extract_components(
        self, root_node: Any, source_code: bytes, file_path: Path
    ) -> List[Component]:
        classes: Dict[str, List[Any]] = {}
        components: List[Component] = []
        for node in root_node.named_children:
            if node.type in _CLASS_NODES:
                name = self._declared_name(node)
                if name:
                    classes.setdefault(name, []).append(node)
            elif node.type == "protocol_declaration":
                components.extend(self._protocol_components(node, file_path))
            elif node.type == "function_definition":
                component = self._function_component(node, file_path)
                if component:
                    components.append(component)
        for name, nodes in classes.items():
            components.extend(self._class_components(name, nodes, file_path))
        return components

    def extract_function_parameters(
        self, function_node: Any, source_lines: List[str]
    ) -> List[Parameter]:
        parameters: List[Parameter] = []
        for child in function_node.named_children:
            if child.type != "method_parameter":
                continue
            names = [part for part in child.named_children if part.type == "identifier"]
            types = [part for part in child.named_children if part.type == "method_type"]
            if names:
                parameters.append(
                    Parameter(
                        name=self._get_node_text_simple(names[-1]),
                        type_hint=self._get_node_text_simple(types[0]).strip("()")
                        if types
                        else None,
                        required=True,
                    )
                )
        return parameters

    def _declared_name(self, node: Any) -> Optional[str]:
        for child in node.named_children:
            if child.type == "identifier":
                return self._get_node_text_simple(child)
        return None

    def _selector(self, method: Any) -> Optional[str]:
        keywords = [
            self._get_node_text_simple(child)
            for child in method.named_children
            if child.type == "identifier"
        ]
        if not keywords:
            return None
        if any(child.type == "method_parameter" for child in method.named_children):
            return "".join(f"{keyword}:" for keyword in keywords)
        return keywords[0]

    def _component(
        self,
        node: Any,
        name: str,
        component_type: ComponentType,
        file_path: Path,
        parent_id: Optional[str] = None,
        **details: Any,
    ) -> Component:
        attributes = ComponentAttributes(
            signature=self._first_line_signature(node),
            line_count=node.end_point[0] - node.start_point[0] + 1,
            **details,
        )
        return self._create_component(
            self.make_id(file_path, name, parent_id),
            component_type,
            node,
            file_path,
            "objective-c",
            attributes,
            parent_id,
        )

    def _method_component(
        self, method: Any, file_path: Path, parent_id: str, is_abstract: bool
    ) -> Optional[Component]:
        selector = self._selector(method)
        if not selector:
            return None
        return self._component(
            method,
            selector,
            ComponentType.METHOD,
            file_path,
            parent_id,
            parameters=self.extract_function_parameters(method, []),
            is_abstract=is_abstract,
            is_static=self._get_node_text_simple(method).startswith("+"),
        )

    def _class_components(
        self, name: str, nodes: List[Any], file_path: Path
    ) -> List[Component]:
        # The implementation is the class's source; the interface only declares.
        main = next((n for n in nodes if n.type == "class_implementation"), nodes[0])
        class_component = self._component(main, name, ComponentType.CLASS, file_path)
        components = [class_component]
        implemented: set = set()
        for node in nodes:
            for method in self._methods(node, "method_definition"):
                component = self._method_component(method, file_path, class_component.id, False)
                if component:
                    implemented.add(component.id)
                    components.append(component)
        for node in nodes:
            for method in self._methods(node, "method_declaration"):
                component = self._method_component(method, file_path, class_component.id, True)
                if component and component.id not in implemented:
                    components.append(component)
        return components

    def _methods(self, container: Any, node_type: str) -> List[Any]:
        found = []
        for child in container.named_children:
            if child.type == node_type:
                found.append(child)
            elif child.type == "implementation_definition":
                found.extend(part for part in child.named_children if part.type == node_type)
        return found

    def _protocol_components(self, node: Any, file_path: Path) -> List[Component]:
        name = self._declared_name(node)
        if not name:
            return []
        protocol = self._component(node, name, ComponentType.INTERFACE, file_path)
        methods = (
            self._method_component(method, file_path, protocol.id, True)
            for method in self._descendants(node)
            if method.type == "method_declaration"
        )
        return [protocol, *(method for method in methods if method)]

    def _descendants(self, root_node: Any) -> List[Any]:
        nodes = [root_node]
        for node in nodes:
            nodes.extend(node.named_children)
        return nodes

    def _function_component(self, node: Any, file_path: Path) -> Optional[Component]:
        declarator = node.child_by_field_name("declarator")
        # A pointer return type wraps the function declarator.
        while declarator is not None and declarator.type != "function_declarator":
            declarator = declarator.child_by_field_name("declarator")
        if declarator is None:
            return None
        name = declarator.child_by_field_name("declarator")
        if name is None:
            return None
        return self._component(
            node, self._get_node_text_simple(name), ComponentType.FUNCTION, file_path
        )
