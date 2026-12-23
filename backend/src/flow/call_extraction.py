"""Call extraction from syntax trees for the flow analyzer."""

from typing import TYPE_CHECKING, Any, Dict, List, Tuple

from ..core.logging_utils import get_logger
from ..core.models import Component
from ..parsers.base_parser import MEMBER_REFERENCE_KINDS, TextReferences
from .cloudformation_flow_support import resolve_reference
from .cobol_flow_support import resolve_called_program, resolve_perform
from .flow_language import flow_language
from .sql_flow_support import resolve_object
from .type_inference import (
    extract_argument_types_at_call,
    extract_local_variable_types,
    resolve_call_with_types,
    store_inferred_param_types,
)

if TYPE_CHECKING:
    from .flow_analyzer import FlowAnalyzer

logger = get_logger(__name__)


def calls_from_references(
    analyzer: "FlowAnalyzer",
    references: TextReferences,
    component_lookup: Dict[str, str],
    component_id: str,
) -> List[Tuple[str, int]]:
    """The edges of one component from the references its parser recorded."""
    file_path = analyzer._file_and_parent_by_id[component_id][0]
    name = component_id.rsplit(".", 1)[-1]
    calls_with_lines = []
    for reference in references.references:
        if reference.source_id != name or reference.kind in MEMBER_REFERENCE_KINDS:
            continue
        target_id = resolve_reference(reference.target, file_path, component_lookup)
        if target_id and target_id != component_id:
            calls_with_lines.append((target_id, reference.line))
    return sorted(calls_with_lines, key=lambda call: call[1])


def extract_calls_from_ast(
    analyzer: "FlowAnalyzer",
    root_node: Any,
    start_line: int,
    end_line: int,
    component_lookup: Dict[str, str],
    component_id: str,
    language: str,
    all_components: List[Component],
) -> List[Tuple[str, int]]:
    """Extract function calls with line numbers from AST nodes within line range."""
    if isinstance(root_node, TextReferences):
        return calls_from_references(analyzer, root_node, component_lookup, component_id)

    calls_with_lines = []

    # Get language-specific parser
    language_parser = analyzer._tree_sitter_wrapper.language_parsers.get(language)
    if not language_parser:
        logger.warning(f"No language parser available for {language}")
        return calls_with_lines

    # Extract local variable types for type-based resolution
    local_var_types = extract_local_variable_types(
        analyzer, root_node, start_line, end_line, language, component_id
    )

    call_node_types = language_parser.get_call_node_types()
    function_node_types = language_parser.get_function_node_types()

    def visit_node(node: Any, inside_nested_function: bool = False) -> None:
        node_start_line = node.start_point[0]
        node_end_line = node.end_point[0]

        # Skip nodes completely outside our range
        if node_end_line < start_line or node_start_line > end_line:
            return

        in_range = start_line <= node_start_line <= end_line
        is_nested_function = (
            in_range and node.type in function_node_types and node_start_line > start_line
        )

        # Process call nodes
        if in_range and node.type in call_node_types and not inside_nested_function:
            process_call_node(
                analyzer,
                node,
                calls_with_lines,
                local_var_types,
                component_lookup,
                component_id,
                language,
                language_parser,
                all_components,
            )

        # Process lambda expressions (Python)
        if (
            language == "python"
            and node.type == "lambda"
            and in_range
            and not inside_nested_function
        ):
            extract_calls_from_lambda(
                analyzer, node, calls_with_lines, component_lookup, component_id, language_parser
            )

        # Visit children
        if node_start_line <= end_line:
            for child in node.children:
                visit_node(child, inside_nested_function or is_nested_function)

    visit_node(root_node)
    calls_with_lines.sort(key=lambda x: x[1])
    return calls_with_lines


def process_call_node(
    analyzer: "FlowAnalyzer",
    node: Any,
    calls_with_lines: List[Tuple[str, int]],
    local_var_types: Dict[str, str],
    component_lookup: Dict[str, str],
    component_id: str,
    language: str,
    language_parser: Any,
    all_components: List[Component],
) -> None:
    """Process a single call node and extract call information."""
    call_line = node.start_point[0] + 1
    # For new_expression, children[0] is "new" keyword, children[1] is the class name
    if node.type == "new_expression" and len(node.children) >= 2:
        function_node = node.children[1]
    else:
        # A leaf call node is the call name itself. Ruby needs this: a
        # paren-less zero-argument call (`notify`) is a bare `identifier`,
        # lexically identical to a local variable read, so the grammar emits
        # no call node to descend into. Every other language's call node
        # types are composite, so this falls through to children[0] as before.
        function_node = node.children[0] if node.children else node
    if not function_node:
        return

    call_name = language_parser.extract_call_name(function_node)
    if not call_name:
        return

    # Resolve call target
    if language == "sql":
        # A SQL name means a SQL object, never a same-named symbol of another language.
        target_id = resolve_object(call_name, component_lookup)
    elif language == "cobol" and node.type == "call_statement":
        target_id = resolve_called_program(call_name, component_id, component_lookup)
    elif language == "cobol":
        target_id = resolve_perform(call_name, component_id, component_lookup)
    else:
        target_id = resolve_call_with_types(analyzer, call_name, local_var_types, component_lookup)
    if not target_id and language not in ("sql", "cobol"):
        target_id = analyzer._resolve_call_with_scope(call_name, component_id, component_lookup)
    # Last resort for C#: an extension method called in instance form resolves
    # neither by receiver type nor by its dotted name. Match it by name and
    # receiver type against verified extension methods only.
    if not target_id and language == "csharp":
        target_id = analyzer._resolve_extension_call(call_name, local_var_types)

    if target_id and target_id != component_id:
        calls_with_lines.append((target_id, call_line))

        # Store inferred types
        arg_types = extract_argument_types_at_call(analyzer, node, local_var_types, language)
        if arg_types:
            store_inferred_param_types(analyzer, target_id, arg_types, all_components)

        # Dart only: a named argument carries the parameter's own name, so
        # it is recorded by name instead of by position. A positional map
        # cannot express it — see _extract_dart_argument_types.
        if language == "dart":
            analyzer._store_dart_named_param_types(node, target_id, local_var_types)

    # Handle React hooks
    if flow_language(language) in ("typescript", "javascript") and call_name in [
        "useCallback",
        "useMemo",
        "useEffect",
        "useLayoutEffect",
    ]:
        extract_calls_from_hook(
            analyzer, node, calls_with_lines, component_lookup, component_id, language_parser
        )


def extract_calls_from_hook(
    analyzer: "FlowAnalyzer",
    hook_call_node: Any,
    calls_with_lines: List[Tuple[str, int]],
    component_lookup: Dict[str, str],
    component_id: str,
    language_parser: Any,
) -> None:
    """Extract calls from React hook functions like useCallback, useMemo, etc."""
    try:
        # Find the arguments node
        for child in hook_call_node.children:
            if child.type == "arguments":
                # Look for arrow_function or function_expression in arguments
                for arg in child.children:
                    if arg.type in ["arrow_function", "function_expression"]:
                        # Extract calls from the function body
                        extract_calls_from_function_body(
                            analyzer,
                            arg,
                            calls_with_lines,
                            component_lookup,
                            component_id,
                            language_parser,
                        )
                        break
                break
    except Exception as e:
        logger.debug(f"Error extracting calls from hook: {e}")


def extract_calls_from_function_body(
    analyzer: "FlowAnalyzer",
    function_node: Any,
    calls_with_lines: List[Tuple[str, int]],
    component_lookup: Dict[str, str],
    component_id: str,
    language_parser: Any,
) -> None:
    """Extract calls from a function body (arrow function or function expression)."""
    call_node_types = language_parser.get_call_node_types()

    def visit_function_node(node: Any) -> None:
        # Look for call expressions in the function body
        if node.type in call_node_types:
            call_line = node.start_point[0] + 1  # Convert to 1-based line number
            # For new_expression, children[0] is "new", children[1] is the class
            if node.type == "new_expression" and len(node.children) >= 2:
                function_node = node.children[1]
            else:
                function_node = node.children[0] if node.children else None
            if function_node:
                call_name = language_parser.extract_call_name(function_node)
                logger.debug(f"Found call in hook function: {call_name} at line {call_line}")
                if call_name:
                    target_id = analyzer._resolve_call_with_scope(
                        call_name, component_id, component_lookup
                    )
                    if target_id and target_id != component_id:  # Don't include self-calls
                        calls_with_lines.append((target_id, call_line))
                        logger.debug(
                            f"Added hook call: {call_name} -> {target_id} at line {call_line}"
                        )

        # Recursively visit child nodes
        for child in node.children:
            visit_function_node(child)

    visit_function_node(function_node)


def extract_calls_from_lambda(
    analyzer: "FlowAnalyzer",
    lambda_node: Any,
    calls_with_lines: List[Tuple[str, int]],
    component_lookup: Dict[str, str],
    component_id: str,
    language_parser: Any,
) -> None:
    """Extract calls from Python lambda expressions."""
    try:
        # Find the lambda body (expression after ':')
        for child in lambda_node.children:
            if child.type not in ["lambda", "lambda_parameters", ":"]:
                # This is the lambda body expression
                extract_calls_from_function_body(
                    analyzer,
                    child,
                    calls_with_lines,
                    component_lookup,
                    component_id,
                    language_parser,
                )
                break
    except Exception as e:
        logger.debug(f"Error extracting calls from lambda: {e}")


def get_node_text_simple(analyzer: "FlowAnalyzer", node: Any) -> str:
    """Get text content of a node."""
    try:
        # Use tree-sitter's built-in text extraction if available
        if hasattr(node, "text"):
            return node.text.decode("utf-8")
        # Fallback to basic approach
        return "unknown"
    except Exception:
        return "unknown"
