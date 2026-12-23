"""Dart type-flow rules: field receivers and the argument types bound to a callee's parameters."""

from typing import Any, Callable, Dict, List, Optional

from ..core.models import Component
from .dart_flow_support import extract_dart_field_types

NodeTextFn = Callable[[Any], str]


def extract_dart_field_assignments(
    root_node: Any,
    file_component: Component,
    component_lookup: Dict[str, str],
    methods_by_class_suffix: Dict[str, List[Component]],
    get_node_text_fn: NodeTextFn,
) -> None:
    """Register scoped ``<caller>::<field>.<method>`` keys from Dart field types.

    Scoped never bare: a bare key is CAPTURED by other languages, which register
    none. Target prefers the declaring file, then a unique Dart file, else nothing.
    """
    for declaring_class, field, class_name in extract_dart_field_types(root_node, get_node_text_fn):
        targets = [
            comp
            for comp in methods_by_class_suffix.get(class_name, ())
            # A setter is excluded, not merely deduplicated: it shares its
            # getter's bare member name, so both would build the identical
            # key and the later write would decide the target by build
            # order. Only the getter is reachable by a call — a setter runs
            # on assignment, which is not one — so it is the right answer.
            if comp.language == "dart" and comp.attributes.accessor_kind != "set"
        ]
        local_targets = [comp for comp in targets if comp.file_path == file_component.file_path]
        if local_targets:
            targets = local_targets
        elif len({comp.file_path for comp in targets}) > 1:
            # Ambiguous across Dart files with no local declaration to
            # prefer: register nothing rather than let build order pick.
            continue
        if not targets:
            continue
        for caller in methods_by_class_suffix.get(declaring_class, ()):
            if caller.language != "dart" or caller.file_path != file_component.file_path:
                continue
            for target_comp in targets:
                key = f"{caller.id}::{field}.{target_comp.get_simple_name()}"
                component_lookup[key] = target_comp.id


def extract_dart_argument_types(
    call_node: Any, local_var_types: Dict[str, str], get_node_text_fn: NodeTextFn
) -> List[Optional[str]]:
    """Type the POSITIONAL arguments of one Dart call, in positional order.

    Dart buries arguments under ``argument_part``, where the shared reader does not
    look. A named argument gets no positional entry; it is matched by its label.
    """
    arguments = dart_arguments_node(call_node)
    if arguments is None:
        return []

    arg_types: List[Optional[str]] = []
    for child in arguments.children:
        if child.type != "argument":
            continue
        arg_types.append(dart_argument_type(child, local_var_types, get_node_text_fn))
    return arg_types


def dart_arguments_node(call_node: Any) -> Optional[Any]:
    """Find the ``arguments`` node of a Dart call, through ``argument_part``."""
    for child in call_node.children:
        if child.type == "arguments":
            return child
        if child.type == "argument_part":
            for inner in child.children:
                if inner.type == "arguments":
                    return inner
    return None


def dart_argument_type(
    wrapper: Any, local_var_types: Dict[str, str], get_node_text_fn: NodeTextFn
) -> Optional[str]:
    """Return the type of one Dart argument expression, or None.

    Only a BARE identifier is typed. Dart's grammar is flat, so `repo.clone()`
    wraps `identifier(repo)` plus selectors, and reading that identifier would
    report the receiver's type for an expression whose value is the call's
    result. That is a wrong binding rather than a missing one, so anything
    composite yields None — the same answer the shared reader gives.
    """
    children = [child for child in wrapper.children if child.type != "comment"]
    if len(children) != 1 or children[0].type != "identifier":
        return None
    return local_var_types.get(get_node_text_fn(children[0]))


def store_dart_named_param_types(
    named_param_types: Dict[str, Dict[str, str]],
    call_node: Any,
    target_function_id: str,
    local_var_types: Dict[str, str],
    get_node_text_fn: NodeTextFn,
) -> None:
    """Record a Dart named argument's type against the parameter it names.

    A label identifies its parameter, so no positional alignment applies. Separate
    from the shared positional map, whose index cannot express a name. First wins.
    """
    arguments = dart_arguments_node(call_node)
    if arguments is None:
        return

    for child in arguments.children:
        if child.type != "named_argument":
            continue
        label = next((part for part in child.children if part.type == "label"), None)
        if label is None:
            continue
        name = next(
            (get_node_text_fn(part) for part in label.children if part.type == "identifier"),
            None,
        )
        if not name or name == "unknown":
            continue
        # The label's own identifier is nested inside the `label` node, so the
        # value is whatever else the wrapper holds. Only a BARE identifier is
        # typed, as on the positional path: `handler: repo.clone()` puts
        # `repo` here followed by selectors, and reading it would bind the
        # receiver's type to a parameter whose value is the call's result.
        value_parts = [part for part in child.children if part.type not in ("label", "comment")]
        if len(value_parts) != 1 or value_parts[0].type != "identifier":
            continue
        arg_type = local_var_types.get(get_node_text_fn(value_parts[0]))
        if not arg_type:
            continue
        named_param_types.setdefault(target_function_id, {}).setdefault(name, arg_type)
