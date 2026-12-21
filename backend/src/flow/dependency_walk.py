"""Dependency walks and coupling assessment behind the flow analyzer's trace and analysis."""

from typing import TYPE_CHECKING, List, Set

from ..core.models import CallType, CouplingStrength, ExecutionFlow, FlowStep

if TYPE_CHECKING:
    from .flow_analyzer import FlowAnalyzer


def trace_recursive(
    analyzer: "FlowAnalyzer",
    component: str,
    flow: ExecutionFlow,
    visited: Set[str],
    call_stack: List[str],
    max_depth: int,
    current_depth: int,
) -> None:
    """Recursively trace execution flow."""
    if current_depth >= max_depth:
        flow.incomplete = True
        return

    if component in call_stack:
        # Circular call detected
        if component not in flow.circular_calls:
            flow.circular_calls.append(component)
        return

    call_stack.append(component)

    # Get calls sorted by line number
    calls_with_lines = analyzer._call_graph.get(component, [])

    for called_component, line_number in calls_with_lines:
        step = FlowStep(
            sequence_number=len(flow.flow_steps) + 1,
            component=called_component,
            caller=component,
            call_type=CallType.DIRECT,
            file_location=f"{component}:{line_number}",
            line_number=line_number,
        )

        flow.add_step(step)

        if called_component not in visited:
            visited.add(called_component)
            trace_recursive(
                analyzer,
                called_component,
                flow,
                visited,
                call_stack.copy(),
                max_depth,
                current_depth + 1,
            )

    call_stack.pop()


def get_transitive_dependencies(analyzer: "FlowAnalyzer", component: str) -> List[str]:
    """Get all transitive dependencies for a component."""
    transitive = set()
    visited = set()

    def dfs(node: str) -> None:
        if node in visited:
            return
        visited.add(node)

        for dep, _ in analyzer._call_graph.get(node, []):
            if dep != component:  # Avoid self-reference
                transitive.add(dep)
                dfs(dep)

    for direct_dep, _ in analyzer._call_graph.get(component, []):
        dfs(direct_dep)

    # Remove direct dependencies from transitive list
    direct_deps = set(call[0] for call in analyzer._call_graph.get(component, []))
    return list(transitive - direct_deps)


def find_circular_dependencies_for_component(analyzer: "FlowAnalyzer", component: str) -> List[str]:
    """Find circular dependencies involving a specific component."""
    all_cycles = analyzer.detect_circular_dependencies()
    component_cycles = []

    for cycle in all_cycles:
        if component in cycle:
            component_cycles.extend(cycle)

    return list(set(component_cycles))


def calculate_dependency_depth(analyzer: "FlowAnalyzer", component: str) -> int:
    """Calculate maximum dependency depth for a component."""
    visited = set()

    def dfs(node: str, depth: int) -> int:
        if node in visited:
            return depth
        visited.add(node)

        node_max_depth = depth
        for dep, _ in analyzer._call_graph.get(node, []):
            dep_depth = dfs(dep, depth + 1)
            node_max_depth = max(node_max_depth, dep_depth)

        return node_max_depth

    return dfs(component, 0)


def assess_coupling_strength(dependencies: List[str], dependents: List[str]) -> CouplingStrength:
    """Assess coupling strength based on dependency counts."""
    total_connections = len(dependencies) + len(dependents)

    if total_connections <= 2:
        return CouplingStrength.LOW
    elif total_connections <= 5:
        return CouplingStrength.MEDIUM
    else:
        return CouplingStrength.HIGH
