"""Local variable types for Objective-C."""

from typing import Any, Callable, Optional, Tuple

NodeTextFn = Callable[[Any], str]


def extract_objc_assignment_type(
    node: Any, get_node_text_fn: NodeTextFn
) -> Tuple[Optional[str], Optional[str]]:
    """``(name, class)`` of a local declared as ``Foo *name``."""
    type_node = node.child_by_field_name("type")
    declarator = node.child_by_field_name("declarator")
    if type_node is None or type_node.type != "type_identifier":
        return None, None
    while declarator is not None and declarator.type != "identifier":
        declarator = declarator.child_by_field_name("declarator")
    if declarator is None:
        return None, None
    return get_node_text_fn(declarator), get_node_text_fn(type_node)
