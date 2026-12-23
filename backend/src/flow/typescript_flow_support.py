"""TypeScript flow-support: the class-field type information the call-graph
resolver needs for a field receiver.

A method body routinely calls through a class field — ``this.svc.update()`` —
but the resolver only knows a receiver's type for *local* variables. A field's
type lives on the class, not in the method, so without this module the edge is
dropped and the component's trace flow comes back empty.

Two TypeScript forms declare a typed field:

  class C {
    private readonly svc: Svc;                 // field definition
    constructor(private readonly dep: Dep) {}  // constructor PARAMETER PROPERTY
  }

A constructor parameter becomes a field only when it carries an accessibility
modifier (``public``/``private``/``protected``) or ``readonly`` — a bare
parameter is just a parameter. Both forms are returned here as
``(declaring_class, field_name, type_name)`` triples so a receiver key can be
scoped to methods of the class that DECLARES the field (one file may declare
several classes). Only a simple class type (a ``type_identifier``) is reported;
``string`` and generics like ``Promise<Checkout>`` name no single component and
are deliberately skipped to keep resolution high-precision.

Plain JavaScript has no type annotations, so this returns nothing for ``.js``
files — that case (``this.x = new Foo()`` in the constructor) is a separate,
assignment-based mechanism.
"""

from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from ..core.models import Component
from .flow_language import flow_language

NodeTextFn = Callable[[Any], str]

# tree-sitter-typescript node types.
_CLASS_NODE_TYPES = frozenset({"class_declaration", "class"})
_CLASS_BODY = "class_body"
_CLASS_NAME = "type_identifier"
_FIELD_DEFINITION = "public_field_definition"
_METHOD = "method_definition"
_PROPERTY_ID = "property_identifier"
_FORMAL_PARAMETERS = "formal_parameters"
_PARAMETER_NODE_TYPES = frozenset({"required_parameter", "optional_parameter"})
# Presence of either marks a constructor parameter as a field (parameter property).
_FIELD_MODIFIERS = frozenset({"accessibility_modifier", "readonly"})
_TYPE_ANNOTATION = "type_annotation"
_SIMPLE_TYPE = "type_identifier"


def extract_typescript_field_types(
    root_node: Any, get_node_text_fn: NodeTextFn
) -> List[Tuple[str, str, str]]:
    """Return ``(declaring_class, field_name, type_name)`` for every typed field.

    Covers both class field definitions and constructor parameter properties.
    Deduplicated on ``(class, field)`` so a field annotated once is not reported
    twice. Order follows document order.
    """
    results: List[Tuple[str, str, str]] = []
    seen: Set[Tuple[str, str]] = set()

    def record(class_name: str, field: Optional[str], type_name: Optional[str]) -> None:
        if not field or not type_name:
            return
        if (class_name, field) in seen:
            return
        seen.add((class_name, field))
        results.append((class_name, field, type_name))

    def visit_class(class_node: Any) -> None:
        class_name = _first_child_text(class_node, _CLASS_NAME, get_node_text_fn)
        body = _first_child_of_type(class_node, _CLASS_BODY)
        if not class_name or body is None:
            return
        for member in body.children:
            if member.type == _FIELD_DEFINITION:
                record(
                    class_name,
                    _first_child_text(member, _PROPERTY_ID, get_node_text_fn),
                    _annotation_type(member, get_node_text_fn),
                )
            elif member.type == _METHOD and _method_name(member, get_node_text_fn) == "constructor":
                params = _first_child_of_type(member, _FORMAL_PARAMETERS)
                if params is None:
                    continue
                for param in params.children:
                    if param.type not in _PARAMETER_NODE_TYPES:
                        continue
                    # A parameter declares a field only if it carries a modifier.
                    if not any(c.type in _FIELD_MODIFIERS for c in param.children):
                        continue
                    record(
                        class_name,
                        _first_child_text(param, "identifier", get_node_text_fn),
                        _annotation_type(param, get_node_text_fn),
                    )

    # Explicit stack rather than recursion: a deeply nested module could exhaust
    # the interpreter's stack and drop every field-receiver edge in the file.
    stack = [root_node]
    while stack:
        current = stack.pop()
        if current.type in _CLASS_NODE_TYPES:
            visit_class(current)
        stack.extend(reversed(current.children))
    return results


# ── internals ───────────────────────────────────────────────────────────────


def _text(node: Optional[Any], get_node_text_fn: NodeTextFn) -> Optional[str]:
    """Read one node's text, mapping the failure sentinel onto None."""
    if node is None:
        return None
    value = get_node_text_fn(node)
    if not value or value == "unknown":
        return None
    return value


def _first_child_of_type(node: Any, type_name: str) -> Optional[Any]:
    for child in node.children:
        if child.type == type_name:
            return child
    return None


def _first_child_text(
    node: Any, type_name: str, get_node_text_fn: NodeTextFn
) -> Optional[str]:
    return _text(_first_child_of_type(node, type_name), get_node_text_fn)


def _method_name(method_node: Any, get_node_text_fn: NodeTextFn) -> Optional[str]:
    return _first_child_text(method_node, _PROPERTY_ID, get_node_text_fn)


def _annotation_type(node: Any, get_node_text_fn: NodeTextFn) -> Optional[str]:
    """Return the simple class type named by the node's ``type_annotation``.

    None when the member has no annotation or the annotation is not a plain
    class name (``string``, a union, or a generic like ``Promise<Checkout>``) —
    those name no single component to route to.
    """
    annotation = _first_child_of_type(node, _TYPE_ANNOTATION)
    if annotation is None:
        return None
    return _first_child_text(annotation, _SIMPLE_TYPE, get_node_text_fn)


def extract_typescript_field_assignments(
    root_node: Any,
    file_component: Component,
    component_lookup: Dict[str, str],
    methods_by_class_suffix: Dict[str, List[Component]],
    get_node_text_fn: NodeTextFn,
) -> None:
    """Register scoped ``<caller>::this.<field>.<method>`` keys from TS fields.

    The TS call-name for ``this.svc.update()`` is literally
    ``this.svc.update`` (see TypeScriptParser.extract_call_name), so the key
    carries the ``this.`` prefix verbatim. Scoped to the declaring class's
    own methods — never a bare key — so ``this.svc`` binds to the field's
    type and not to a same-named method on another class, and so other
    languages' resolution is unaffected.
    """
    for declaring_class, field, type_name in extract_typescript_field_types(
        root_node, get_node_text_fn
    ):
        targets = [
            comp
            for comp in methods_by_class_suffix.get(type_name, ())
            if flow_language(comp.language) in ("typescript", "javascript")
        ]
        local_targets = [comp for comp in targets if comp.file_path == file_component.file_path]
        if local_targets:
            targets = local_targets
        elif len({comp.file_path for comp in targets}) > 1:
            # Ambiguous across files with no local declaration to prefer:
            # register nothing rather than let build order pick a winner.
            continue
        if not targets:
            continue
        for caller in methods_by_class_suffix.get(declaring_class, ()):
            if (
                flow_language(caller.language) not in ("typescript", "javascript")
                or caller.file_path != file_component.file_path
            ):
                continue
            for target_comp in targets:
                key = f"{caller.id}::this.{field}.{target_comp.get_simple_name()}"
                component_lookup[key] = target_comp.id


def extract_typescript_assignment_type(
    node: Any, get_node_text_fn: NodeTextFn
) -> Tuple[Optional[str], Optional[str]]:
    """Extract (var_name, type_name) from TypeScript variable declaration."""
    var_name = None
    type_name = None

    for child in node.children:
        # Get variable name
        if child.type == "identifier":
            var_name = get_node_text_fn(child)

        # Get type annotation
        elif child.type == "type_annotation":
            for subchild in child.children:
                if subchild.type == "type_identifier":
                    type_name = get_node_text_fn(subchild)

        # Get type from constructor
        elif child.type == "new_expression":
            for subchild in child.children:
                if subchild.type == "identifier":
                    type_name = get_node_text_fn(subchild)

    return var_name, type_name


def extract_typescript_parameter_types(
    node: Any, function_start_line: int, get_node_text_fn: NodeTextFn
) -> Dict[str, str]:
    """Extract parameter type annotations from TypeScript function definition."""
    param_types = {}

    # Look for the declaration at the start line. The root and an ``export`` wrapper start on
    # the same line as what they hold, and have no parameters of their own.
    if node.start_point[0] != function_start_line or node.type in ("program", "export_statement"):
        for child in node.children:
            if child.start_point[0] <= function_start_line:
                param_types.update(
                    extract_typescript_parameter_types(child, function_start_line, get_node_text_fn)
                )
        return param_types

    # Extract from formal_parameters
    for child in node.children:
        if child.type == "formal_parameters":
            for param_child in child.children:
                if param_child.type == "required_parameter":
                    param_name = None
                    type_name = None
                    for subchild in param_child.children:
                        if subchild.type == "identifier":
                            param_name = get_node_text_fn(subchild)
                        elif subchild.type == "type_annotation":
                            for type_child in subchild.children:
                                if type_child.type == "type_identifier":
                                    type_name = get_node_text_fn(type_child)
                    if param_name and type_name:
                        param_types[param_name] = type_name

    return param_types


def get_typescript_parameter_names(
    node: Any, function_start_line: int, get_node_text_fn: NodeTextFn
) -> List[str]:
    """Extract TypeScript parameter names in order."""
    param_names = []

    if node.start_point[0] == function_start_line:
        for child in node.children:
            if child.type == "formal_parameters":
                for param_child in child.children:
                    if param_child.type in ["required_parameter", "optional_parameter"]:
                        for subchild in param_child.children:
                            if subchild.type == "identifier":
                                param_names.append(get_node_text_fn(subchild))
                                break
        if param_names:
            return param_names

    # Search children
    for child in node.children:
        result = get_typescript_parameter_names(child, function_start_line, get_node_text_fn)
        if result:
            return result

    return param_names
