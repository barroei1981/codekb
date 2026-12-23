"""Python-specific flow analysis support functions."""

from typing import Any, Callable, Dict, List, Optional, Tuple

from ..core.logging_utils import get_logger
from ..core.models import Component

logger = get_logger(__name__)

NodeTextFn = Callable[[Any], str]


def extract_instance_assignments(
    root_node: Any,
    component_lookup: Dict[str, str],
    methods_by_class_suffix: Dict[str, List[Component]],
    get_node_text_fn: NodeTextFn,
    lines: Optional[range] = None,
) -> None:
    """Extract self._attr = ClassName() assignments from __init__ method."""

    def visit_node(node: Any) -> None:
        # Look for assignment statements: self._attr = ClassName()
        if node.type == "assignment" and (lines is None or node.start_point[0] in lines):
            if len(node.children) >= 3:
                left_node = node.children[0]  # self._attr
                right_node = node.children[2]  # ClassName()

                # Check if left side is self._attribute
                if (
                    left_node.type == "attribute"
                    and len(left_node.children) >= 3
                    and get_node_text_fn(left_node.children[0]) == "self"
                ):
                    attr_name = get_node_text_fn(left_node.children[2])

                    # Check if right side is a constructor call
                    if right_node.type == "call" and right_node.children:
                        class_name = get_node_text_fn(right_node.children[0])

                        # Resolve methods through the precomputed class-suffix
                        # index instead of scanning every component per assignment.
                        for target_comp in methods_by_class_suffix.get(class_name, ()):
                            method_name = target_comp.get_simple_name()
                            attr_call = f"self.{attr_name}.{method_name}"
                            component_lookup[attr_call] = target_comp.id

        # Recursively visit children
        for child in node.children:
            visit_node(child)

    visit_node(root_node)


def extract_python_assignment_type(
    node: Any, get_node_text_fn: NodeTextFn
) -> Tuple[Optional[str], Optional[str]]:
    """Extract (var_name, type_name) from Python assignment."""
    if len(node.children) < 3:
        return None, None

    left_node = node.children[0]
    right_node = node.children[2]

    # Get variable name
    var_name = get_node_text_fn(left_node)

    # Pattern 1: api = EcommerceAPI()
    if right_node.type == "call" and right_node.children:
        constructor_node = right_node.children[0]
        # Handle simple identifier or attribute (e.g., module.Class)
        if constructor_node.type == "identifier":
            type_name = get_node_text_fn(constructor_node)
            return var_name, type_name
        elif constructor_node.type == "attribute":
            # For module.Class(), extract just the Class name
            if len(constructor_node.children) >= 3:
                type_name = get_node_text_fn(constructor_node.children[2])
                return var_name, type_name

    # Pattern 2: api: EcommerceAPI = ...
    if left_node.type == "typed_parameter":
        for child in left_node.children:
            if child.type == "type":
                type_name = get_node_text_fn(child)
                # Extract just variable name from typed_parameter
                for subchild in left_node.children:
                    if subchild.type == "identifier":
                        var_name = get_node_text_fn(subchild)
                        return var_name, type_name

    return var_name, None


def extract_python_parameter_types(
    node: Any, function_start_line: int, get_node_text_fn: NodeTextFn
) -> Dict[str, str]:
    """Extract parameter type annotations from Python function definition."""
    param_types = {}

    # Only process if this is the function definition at the start line
    if node.type == "function_definition" and node.start_point[0] == function_start_line:
        # Found the function, extract parameters
        for child in node.children:
            if child.type == "parameters":
                for param_child in child.children:
                    if param_child.type == "typed_parameter":
                        # Extract param_name: Type
                        param_name = None
                        type_name = None
                        for subchild in param_child.children:
                            if subchild.type == "identifier":
                                param_name = get_node_text_fn(subchild)
                            elif subchild.type == "type":
                                type_name = get_node_text_fn(subchild)
                        if param_name and type_name:
                            param_types[param_name] = type_name
                            logger.debug(f"Extracted parameter type: {param_name} -> {type_name}")
        return param_types

    # Search children recursively
    for child in node.children:
        param_types.update(
            extract_python_parameter_types(child, function_start_line, get_node_text_fn)
        )

    return param_types


def get_python_parameter_names(
    node: Any, function_start_line: int, get_node_text_fn: NodeTextFn
) -> List[str]:
    """Extract Python parameter names in order."""
    param_names = []

    if node.type == "function_definition" and node.start_point[0] == function_start_line:
        for child in node.children:
            if child.type == "parameters":
                for param_child in child.children:
                    if param_child.type == "identifier":
                        param_names.append(get_node_text_fn(param_child))
                    elif param_child.type == "typed_parameter":
                        for subchild in param_child.children:
                            if subchild.type == "identifier":
                                param_names.append(get_node_text_fn(subchild))
                                break
                    elif param_child.type == "default_parameter":
                        if param_child.children:
                            param_names.append(get_node_text_fn(param_child.children[0]))
        return param_names

    # Search children
    for child in node.children:
        result = get_python_parameter_names(child, function_start_line, get_node_text_fn)
        if result:
            return result

    return param_names
