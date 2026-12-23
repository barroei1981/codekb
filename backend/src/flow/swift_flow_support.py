"""Type inference for Swift values."""

from typing import Any, Callable, Optional, Tuple

NodeTextFn = Callable[[Any], str]


def _constructed_type(node: Any, get_node_text_fn: NodeTextFn) -> Optional[str]:
    """The type ``Foo(...)`` constructs: an application of a capitalised name, else ``None``."""
    if node is None or node.type != "call_expression" or not node.named_children:
        return None
    callee = node.named_children[0]
    if callee.type != "simple_identifier":
        return None
    name = get_node_text_fn(callee)
    return name if name[:1].isupper() else None


def extract_swift_assignment_type(
    node: Any, get_node_text_fn: NodeTextFn
) -> Tuple[Optional[str], Optional[str]]:
    """``(name, type)`` of a ``let`` or ``var`` that constructs its value."""
    name = node.child_by_field_name("name")
    type_name = _constructed_type(node.child_by_field_name("value"), get_node_text_fn)
    if name is None or not type_name:
        return None, None
    return get_node_text_fn(name), type_name
