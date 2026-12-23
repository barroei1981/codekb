"""Type inference for Scala values."""

from typing import Any, Callable, Optional, Tuple

NodeTextFn = Callable[[Any], str]


def _constructed_type(node: Any, get_node_text_fn: NodeTextFn) -> Optional[str]:
    """The class ``new Foo()`` or a companion application ``Foo()`` constructs, else ``None``."""
    if node is None:
        return None
    if node.type == "instance_expression":
        named = [child for child in node.named_children if child.type != "arguments"]
        type_node = named[0] if named else None
    elif node.type == "call_expression":
        type_node = node.child_by_field_name("function")
        # An application of a capitalised name is, by convention, a construction.
        if type_node is None or type_node.type != "identifier":
            return None
        if not get_node_text_fn(type_node)[:1].isupper():
            return None
    else:
        return None
    if type_node is None:
        return None
    return get_node_text_fn(type_node).split("[")[0].split(".")[-1]


def extract_scala_assignment_type(
    node: Any, get_node_text_fn: NodeTextFn
) -> Tuple[Optional[str], Optional[str]]:
    """``(name, type)`` of a ``val`` or ``var`` that constructs its value."""
    name = node.child_by_field_name("pattern")
    type_name = _constructed_type(node.child_by_field_name("value"), get_node_text_fn)
    if name is None or name.type != "identifier" or not type_name:
        return None, None
    return get_node_text_fn(name), type_name
