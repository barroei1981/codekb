"""Type inference for Groovy variables."""

from typing import Any, Callable, Optional, Tuple

NodeTextFn = Callable[[Any], str]


def _constructed_type(node: Any, get_node_text_fn: NodeTextFn) -> Optional[str]:
    """The class ``new Foo()`` constructs, else ``None``."""
    if node is None or node.type != "object_creation_expression":
        return None
    type_node = node.child_by_field_name("type")
    if type_node is None:
        return None
    return get_node_text_fn(type_node).split("<")[0].split(".")[-1]


def extract_groovy_assignment_type(
    node: Any, get_node_text_fn: NodeTextFn
) -> Tuple[Optional[str], Optional[str]]:
    """``(name, type)`` of a local variable that is constructed where it is declared."""
    declarator = node.child_by_field_name("declarator")
    if declarator is None:
        return None, None
    name = declarator.child_by_field_name("name")
    type_name = _constructed_type(declarator.child_by_field_name("value"), get_node_text_fn)
    if name is None or not type_name:
        return None, None
    return get_node_text_fn(name), type_name
