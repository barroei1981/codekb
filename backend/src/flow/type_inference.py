"""Local-variable, parameter and argument type inference for the flow analyzer."""

from typing import TYPE_CHECKING, Any, Dict, List, Optional

from ..core.logging_utils import get_logger
from ..core.models import Component
from .cpp_flow_support import (
    extract_cpp_assignment_type,
    extract_cpp_parameter_types,
    get_cpp_parameter_names,
)
from .csharp_flow_support import (
    extract_csharp_assignment_type,
    extract_csharp_parameter_types,
    get_csharp_parameter_names,
)
from .dart_flow_support import (
    extract_dart_assignment_type,
    extract_dart_parameter_types,
    get_dart_parameter_names,
)
from .flow_language import flow_language
from .go_flow_support import (
    extract_go_assignment_type,
    extract_go_parameter_types,
    get_go_parameter_names,
)
from .groovy_flow_support import extract_groovy_assignment_type
from .java_flow_support import (
    extract_java_assignment_type,
    extract_java_parameter_types,
    get_java_parameter_names,
)
from .kotlin_flow_support import (
    extract_kotlin_assignment_type,
    extract_kotlin_parameter_types,
    get_kotlin_parameter_names,
)
from .objc_flow_support import extract_objc_assignment_type
from .php_flow_support import (
    extract_php_assignment_type,
    extract_php_parameter_types,
    get_php_parameter_names,
)
from .python_flow_support import (
    extract_python_assignment_type,
    extract_python_parameter_types,
    get_python_parameter_names,
)
from .ruby_flow_support import extract_ruby_assignment_type, get_ruby_parameter_names
from .rust_flow_support import (
    extract_rust_assignment_type,
    extract_rust_parameter_types,
    get_rust_parameter_names,
)
from .scala_flow_support import extract_scala_assignment_type
from .swift_flow_support import extract_swift_assignment_type
from .typescript_flow_support import (
    extract_typescript_assignment_type,
    extract_typescript_parameter_types,
    get_typescript_parameter_names,
)

if TYPE_CHECKING:
    from .flow_analyzer import FlowAnalyzer

logger = get_logger(__name__)


def extract_local_variable_types(
    analyzer: "FlowAnalyzer",
    root_node: Any,
    start_line: int,
    end_line: int,
    language: str,
    component_id: str,
) -> Dict[str, str]:
    """Extract variable->type mappings from assignments and parameters in function scope."""
    language = flow_language(language)
    var_types = {}

    # First, add inferred parameter types from call sites (inter-procedural)
    if component_id in analyzer._inferred_param_types:
        param_names = get_parameter_names(analyzer, root_node, start_line, language)
        inferred_types = analyzer._inferred_param_types[component_id]

        for param_idx, param_type in inferred_types.items():
            if param_idx < len(param_names):
                param_name = param_names[param_idx]
                var_types[param_name] = param_type
                logger.debug(f"Using inferred type for {component_id}.{param_name}: {param_type}")

    # Dart only: named arguments are recorded against the parameter they name,
    # so no sequence is consulted. Applied before the local annotations below,
    # so an annotation written on the parameter still wins.
    if language == "dart" and component_id in analyzer._dart_inferred_named_param_types:
        var_types.update(analyzer._dart_inferred_named_param_types[component_id])

    # Second, extract function parameters with type annotations (local)
    if language == "python":
        param_types = extract_python_parameter_types(
            root_node, start_line, analyzer._get_node_text_simple
        )
        var_types.update(param_types)
    elif language in ("typescript", "javascript"):
        param_types = extract_typescript_parameter_types(
            root_node, start_line, analyzer._get_node_text_simple
        )
        var_types.update(param_types)
    elif language == "java":
        param_types = extract_java_parameter_types(
            root_node, start_line, analyzer._get_node_text_simple
        )
        var_types.update(param_types)
    elif language == "go":
        param_types = extract_go_parameter_types(
            root_node, start_line, analyzer._get_node_text_simple
        )
        var_types.update(param_types)
    elif language == "kotlin":
        param_types = extract_kotlin_parameter_types(
            root_node, start_line, analyzer._get_node_text_simple
        )
        var_types.update(param_types)
    elif language == "csharp":
        param_types = extract_csharp_parameter_types(
            root_node, start_line, analyzer._get_node_text_simple
        )
        var_types.update(param_types)
    elif language == "rust":
        param_types = extract_rust_parameter_types(
            root_node, start_line, analyzer._get_node_text_simple
        )
        var_types.update(param_types)
    elif language == "php":
        param_types = extract_php_parameter_types(
            root_node, start_line, analyzer._get_node_text_simple
        )
        var_types.update(param_types)
    elif language in ("cpp", "c"):
        param_types = extract_cpp_parameter_types(
            root_node, start_line, analyzer._get_node_text_simple
        )
        var_types.update(param_types)
    elif language == "dart":
        param_types = extract_dart_parameter_types(
            root_node, start_line, analyzer._get_node_text_simple
        )
        var_types.update(param_types)

    def visit_node(node: Any) -> None:
        # Check if node is within function scope
        node_start = node.start_point[0]
        node_end = node.end_point[0]

        # Skip nodes completely outside our range
        if node_end < start_line or node_start > end_line:
            return

        # Process nodes that overlap with our range
        in_range = start_line <= node_start <= end_line

        # Python: assignment node
        if in_range and language == "python" and node.type == "assignment":
            var_name, type_name = extract_python_assignment_type(
                node, analyzer._get_node_text_simple
            )
            if var_name and type_name:
                var_types[var_name] = type_name

        # Groovy: local_variable_declaration
        elif in_range and language == "groovy" and node.type == "local_variable_declaration":
            var_name, type_name = extract_groovy_assignment_type(
                node, analyzer._get_node_text_simple
            )
            if var_name and type_name:
                var_types[var_name] = type_name

        # Swift: property_declaration (let x = Foo())
        elif in_range and language == "swift" and node.type == "property_declaration":
            var_name, type_name = extract_swift_assignment_type(
                node, analyzer._get_node_text_simple
            )
            if var_name and type_name:
                var_types[var_name] = type_name

        # Objective-C: declaration (Foo *x = ...)
        elif in_range and language == "objective-c" and node.type == "declaration":
            var_name, type_name = extract_objc_assignment_type(
                node, analyzer._get_node_text_simple
            )
            if var_name and type_name:
                var_types[var_name] = type_name

        # Scala: val_definition, var_definition
        elif (
            in_range and language == "scala" and node.type in ("val_definition", "var_definition")
        ):
            var_name, type_name = extract_scala_assignment_type(
                node, analyzer._get_node_text_simple
            )
            if var_name and type_name:
                var_types[var_name] = type_name

        # TypeScript/JavaScript: variable_declarator
        elif (
            in_range
            and language in ("typescript", "javascript")
            and node.type == "variable_declarator"
        ):
            var_name, type_name = extract_typescript_assignment_type(
                node, analyzer._get_node_text_simple
            )
            if var_name and type_name:
                var_types[var_name] = type_name

        # Java: local_variable_declaration
        elif in_range and language == "java" and node.type == "local_variable_declaration":
            var_name, type_name = extract_java_assignment_type(node, analyzer._get_node_text_simple)
            if var_name and type_name:
                var_types[var_name] = type_name

        # Go: var_declaration, short_var_declaration
        elif in_range and language == "go" and node.type in ["var_spec", "short_var_declaration"]:
            var_name, type_name = extract_go_assignment_type(node, analyzer._get_node_text_simple)
            if var_name and type_name:
                var_types[var_name] = type_name

        # Kotlin: property_declaration
        elif in_range and language == "kotlin" and node.type == "property_declaration":
            var_name, type_name = extract_kotlin_assignment_type(
                node, analyzer._get_node_text_simple
            )
            if var_name and type_name:
                var_types[var_name] = type_name

        # C#: local_declaration_statement
        elif in_range and language == "csharp" and node.type == "local_declaration_statement":
            var_name, type_name = extract_csharp_assignment_type(
                node, analyzer._get_node_text_simple
            )
            if var_name and type_name:
                var_types[var_name] = type_name

        # Rust: let_declaration
        elif in_range and language == "rust" and node.type == "let_declaration":
            var_name, type_name = extract_rust_assignment_type(node, analyzer._get_node_text_simple)
            if var_name and type_name:
                var_types[var_name] = type_name

        # PHP: assignment_expression ($x = new Foo())
        elif in_range and language == "php" and node.type == "assignment_expression":
            var_name, type_name = extract_php_assignment_type(node, analyzer._get_node_text_simple)
            if var_name and type_name:
                var_types[var_name] = type_name

        # C/C++: declaration (Foo x; / Foo* p = new Foo();) or reassignment
        elif (
            in_range
            and language in ("cpp", "c")
            and node.type in ("declaration", "assignment_expression")
        ):
            var_name, type_name = extract_cpp_assignment_type(node, analyzer._get_node_text_simple)
            if var_name and type_name:
                var_types[var_name] = type_name

        # Ruby: assignment / operator_assignment (x = Foo.new, @x ||= Foo.new)
        elif in_range and language == "ruby" and node.type in ("assignment", "operator_assignment"):
            var_name, type_name = extract_ruby_assignment_type(node, analyzer._get_node_text_simple)
            if var_name and type_name:
                var_types[var_name] = type_name

        # Dart: `var r = Repo();`, each further variable of a multi-variable
        # declaration, a reassignment, and each typed `variable_pattern` —
        # which covers destructuring, if-case, switch case and pattern for-in.
        elif (
            in_range
            and language == "dart"
            and node.type
            in (
                "local_variable_declaration",
                "initialized_identifier",
                "assignment_expression",
                "variable_pattern",
            )
        ):
            var_name, type_name = extract_dart_assignment_type(node, analyzer._get_node_text_simple)
            if var_name and type_name:
                var_types[var_name] = type_name

        # Always recurse to children (they might be in range even if parent isn't)
        for child in node.children:
            visit_node(child)

    visit_node(root_node)
    if language == "csharp":
        # A type name that two C# types declare can't be resolved without
        # namespaces, so leave the variable untyped instead of guessing.
        ambiguous = getattr(analyzer, "_ambiguous_csharp_types", frozenset())
        var_types = {v: t for v, t in var_types.items() if t not in ambiguous}
    return var_types


def resolve_call_with_types(
    analyzer: "FlowAnalyzer",
    call_name: str,
    local_var_types: Dict[str, str],
    component_lookup: Dict[str, str],
) -> Optional[str]:
    """Resolve call using local variable type information."""
    # Check if this is an attribute call (obj.method)
    if "." not in call_name:
        return None

    parts = call_name.split(".", 1)
    var_name = parts[0]
    method_name = parts[1]

    # Look up variable type
    class_name = local_var_types.get(var_name)
    if not class_name:
        return None

    # Try to resolve ClassName.method_name
    resolved_call = f"{class_name}.{method_name}"
    target_id = component_lookup.get(resolved_call)

    if target_id:
        logger.debug(f"Resolved {call_name} -> {target_id} via type {class_name}")
        return target_id

    # Resolve qualified type names (for example, api.EcommerceAPI) through
    # the first-match suffix index built alongside component_lookup.
    target_id = analyzer._typed_method_lookup.get(resolved_call)
    if target_id:
        logger.debug(f"Resolved {call_name} -> {target_id} via full path")
        return target_id

    return None


def extract_argument_types_at_call(
    analyzer: "FlowAnalyzer", call_node: Any, local_var_types: Dict[str, str], language: str
) -> List[Optional[str]]:
    """Extract types of arguments passed in a function call."""
    arg_types = []

    # Dart buries arguments below its call node, so the shared loop finds
    # none and the pass never fired for Dart. Gated on language because
    # eight verified call graphs share this reader; its own test proves it.
    if language == "dart":
        return analyzer._extract_dart_argument_types(call_node, local_var_types)

    # Find arguments node
    for child in call_node.children:
        if child.type in ["argument_list", "arguments"]:
            for arg_child in child.children:
                # Skip punctuation
                if arg_child.type in ["(", ")", ","]:
                    continue

                # Extract argument type
                if arg_child.type == "identifier":
                    arg_name = analyzer._get_node_text_simple(arg_child)
                    arg_type = local_var_types.get(arg_name)
                    arg_types.append(arg_type)
                elif arg_child.type == "attribute":
                    # For obj.attr, try to resolve the type
                    arg_name = analyzer._get_node_text_simple(arg_child)
                    arg_type = local_var_types.get(arg_name)
                    arg_types.append(arg_type)
                else:
                    # Literal, expression, or complex value
                    arg_types.append(None)

    return arg_types


def get_parameter_names(
    analyzer: "FlowAnalyzer", root_node: Any, function_start_line: int, language: str
) -> List[str]:
    """Extract parameter names from function definition in order."""
    language = flow_language(language)
    param_names = []

    if language == "python":
        param_names = get_python_parameter_names(
            root_node, function_start_line, analyzer._get_node_text_simple
        )
    elif language in ("typescript", "javascript"):
        param_names = get_typescript_parameter_names(
            root_node, function_start_line, analyzer._get_node_text_simple
        )
    elif language == "java":
        param_names = get_java_parameter_names(
            root_node, function_start_line, analyzer._get_node_text_simple
        )
    elif language == "go":
        param_names = get_go_parameter_names(
            root_node, function_start_line, analyzer._get_node_text_simple
        )
    elif language == "kotlin":
        param_names = get_kotlin_parameter_names(
            root_node, function_start_line, analyzer._get_node_text_simple
        )
    elif language == "csharp":
        param_names = get_csharp_parameter_names(
            root_node, function_start_line, analyzer._get_node_text_simple
        )
    elif language == "rust":
        param_names = get_rust_parameter_names(
            root_node, function_start_line, analyzer._get_node_text_simple
        )
    elif language == "php":
        param_names = get_php_parameter_names(
            root_node, function_start_line, analyzer._get_node_text_simple
        )
    elif language in ("cpp", "c"):
        param_names = get_cpp_parameter_names(
            root_node, function_start_line, analyzer._get_node_text_simple
        )
    elif language == "ruby":
        param_names = get_ruby_parameter_names(
            root_node, function_start_line, analyzer._get_node_text_simple
        )
    elif language == "dart":
        # Live since the Dart-gated descent landed: 16,146 parameter bindings
        # over three repositories, but exactly one new edge. Returns POSITIONAL
        # names only — declaration order misbinds a named argument (measured).
        param_names = get_dart_parameter_names(
            root_node, function_start_line, analyzer._get_node_text_simple
        )

    return param_names


def store_inferred_param_types(
    analyzer: "FlowAnalyzer",
    target_function_id: str,
    arg_types: List[Optional[str]],
    all_components: List[Component],
) -> None:
    """Store inferred parameter types for a function based on call site arguments."""
    if not arg_types:
        return

    # Initialize if not exists
    if target_function_id not in analyzer._inferred_param_types:
        analyzer._inferred_param_types[target_function_id] = {}

    # Store each argument type by position
    for idx, arg_type in enumerate(arg_types):
        if arg_type:
            # Only store if we don't already have a type for this parameter
            # or if it's the same type (for consistency)
            existing_type = analyzer._inferred_param_types[target_function_id].get(idx)
            if existing_type is None:
                analyzer._inferred_param_types[target_function_id][idx] = arg_type
                logger.debug(f"Inferred type for {target_function_id} param {idx}: {arg_type}")
            elif existing_type != arg_type:
                # Multiple different types - could use union types in future
                logger.debug(
                    f"Conflicting types for {target_function_id} param {idx}: {existing_type} vs {arg_type}"
                )
