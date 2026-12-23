"""Call depth computation and source-annotated call graphs for the flow analyzer."""

from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set

from ..core.logging_utils import get_logger
from ..core.models import ComponentType

if TYPE_CHECKING:
    from .flow_analyzer import FlowAnalyzer

logger = get_logger(__name__)


def get_call_depths(analyzer: "FlowAnalyzer") -> Dict[str, int]:
    """Calculate call depth for all callable components.

    Call depth = maximum number of levels of calls below a component.
    Entry points (functions with deepest call trees) have highest depth.

    Returns:
        Dict mapping component_id to its call depth
    """
    if analyzer._depth_cache is not None:
        return analyzer._depth_cache["depths"]

    # Get callable components
    all_components = analyzer._component_repository.get_all_components()
    callable_components = [
        c for c in all_components if c.type in [ComponentType.FUNCTION, ComponentType.METHOD]
    ]
    callable_ids = {c.id for c in callable_components}

    # Build filtered call graph (only callable-to-callable)
    filtered_cg = build_filtered_call_graph(analyzer, callable_ids)

    # Calculate depths. Iterative + memoized, O(V+E) — see calculate_all_depths.
    import time

    edge_count = sum(len(v) for v in filtered_cg.values())
    logger.info(
        f"Computing call depths for {len(callable_ids)} callable components ({edge_count} edges)..."
    )
    _t0 = time.perf_counter()
    depths = calculate_all_depths(analyzer, filtered_cg, callable_ids)

    # Group by depth
    depth_groups = {}
    for comp_id, depth in depths.items():
        if depth not in depth_groups:
            depth_groups[depth] = []
        depth_groups[depth].append(comp_id)

    max_depth = max(depths.values()) if depths else 0
    logger.info(f"Call depths computed in {time.perf_counter() - _t0:.1f}s (max_depth={max_depth})")

    # Cache results
    analyzer._depth_cache = {
        "depths": depths,
        "depth_groups": depth_groups,
        "max_depth": max_depth,
        "filtered_cg": filtered_cg,
    }

    return depths


def get_components_by_depth(analyzer: "FlowAnalyzer", depth: int) -> List[str]:
    """Get component IDs at specific call depth.

    Args:
        depth: Call depth level

    Returns:
        List of component IDs at that depth
    """
    get_call_depths(
        analyzer,
    )  # Ensure calculated
    return analyzer._depth_cache["depth_groups"].get(depth, [])


def get_max_depth(analyzer: "FlowAnalyzer") -> int:
    """Get maximum call depth in call graph.

    Returns:
        Maximum depth value
    """
    get_call_depths(
        analyzer,
    )  # Ensure calculated
    return analyzer._depth_cache["max_depth"]


def count_components_at_depth(analyzer: "FlowAnalyzer", depth: int) -> int:
    """Count components at specific call depth.

    Args:
        depth: Call depth level

    Returns:
        Number of components at that depth
    """
    return len(get_components_by_depth(analyzer, depth))


def build_filtered_call_graph(
    analyzer: "FlowAnalyzer", callable_ids: Set[str]
) -> Dict[str, List[str]]:
    """Build call graph filtered to only callable components.

    Args:
        callable_ids: Set of callable component IDs

    Returns:
        Filtered call graph
    """
    filtered_cg = {}
    for comp_id in callable_ids:
        if comp_id in analyzer._call_graph:
            deps = analyzer._call_graph[comp_id]
            callable_calls = []
            if isinstance(deps, list):
                for dep in deps:
                    if isinstance(dep, (list, tuple)) and len(dep) >= 1:
                        func_name = dep[0]
                        if func_name in callable_ids:
                            callable_calls.append(func_name)
                    elif isinstance(dep, str) and dep in callable_ids:
                        callable_calls.append(dep)
            filtered_cg[comp_id] = callable_calls
        else:
            filtered_cg[comp_id] = []
    return filtered_cg


def calculate_all_depths(
    analyzer: "FlowAnalyzer", call_graph: Dict[str, List[str]], callable_ids: Set[str]
) -> Dict[str, int]:
    """Call depth for every callable component. Iterative, memoized, O(V+E).

    depth(node) = 0 if it has no callable callees, else
                  1 + max(depth(callee)) over its callees.

    Computes each node's depth exactly once with an explicit stack, memoizing results
    across all roots, and breaks cycles by treating a back-edge to a node still on the
    stack as a 0 contribution.
    """
    UNVISITED, ON_STACK, DONE = 0, 1, 2
    state: Dict[str, int] = {}
    depth: Dict[str, int] = {}

    for root in callable_ids:
        if state.get(root, UNVISITED) == DONE:
            continue
        # Frame: [node, children, next_child_index, max_child_depth_plus_one]
        stack: List[list] = [[root, list(call_graph.get(root, [])), 0, 0]]
        state[root] = ON_STACK
        while stack:
            frame = stack[-1]
            node, children, i = frame[0], frame[1], frame[2]
            if i < len(children):
                child = children[i]
                child_state = state.get(child, UNVISITED)
                if child_state == DONE:
                    # Memoized: fold in the child's depth, then advance.
                    cand = depth[child] + 1
                    if cand > frame[3]:
                        frame[3] = cand
                    frame[2] += 1
                elif child_state == ON_STACK:
                    # Cycle back-edge: contributes 0. Advance past it.
                    frame[2] += 1
                else:
                    # Descend. Do NOT advance i — revisit this child (now
                    # DONE) when we return, so its depth is folded in.
                    state[child] = ON_STACK
                    stack.append([child, list(call_graph.get(child, [])), 0, 0])
            else:
                # All children processed — finalize this node.
                stack.pop()
                depth[node] = frame[3]
                state[node] = DONE

    # Any callable never reached above (shouldn't happen since every id is a
    # root) still gets a depth of 0.
    for cid in callable_ids:
        depth.setdefault(cid, 0)
    return depth


def build_call_graph_with_source(
    analyzer: "FlowAnalyzer", component_id: str, max_depth: int, source_root: Optional[Path] = None
) -> Optional[Dict[str, Any]]:
    """Build call graph with source code for a component.

    Args:
        component_id: Starting component ID
        max_depth: Maximum depth to traverse
        source_root: Root that relative component paths resolve against

    Returns:
        Dictionary containing call graph with source code, or None if not found
    """
    return build_call_graph_with_source_recursive(
        analyzer, component_id, max_depth, set(), source_root
    )


def build_call_graph_with_source_recursive(
    analyzer: "FlowAnalyzer",
    component_id: str,
    max_depth: int,
    visited: Set[str],
    source_root: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Recursively build call graph with source code."""
    if max_depth <= 0 or component_id in visited:
        return None

    visited.add(component_id)
    comp = analyzer._component_repository.find_component(component_id)

    if not comp:
        return None

    # Read source code from file
    source = "Source not available"
    file_path = Path(comp.file_path)
    # Spaces refreshed by older releases stored repo-relative paths.
    if source_root is not None and not file_path.is_absolute():
        file_path = source_root / file_path
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
            source = "".join(lines[comp.line_number - 1 : comp.end_line_number])
    except Exception as e:
        source = f"Error reading source: {e}"

    node = {
        "id": component_id,
        "type": comp.type.value,
        "file": str(comp.file_path),
        "lines": f"{comp.line_number}-{comp.end_line_number}",
        "source": source,
        "calls": [],
    }

    # Get direct calls from the call graph.
    # Share ONE visited set across the whole traversal (no per-child copy):
    # each component is expanded at most once, making this O(V+E) instead of
    # exponential on dense graphs (a function reachable by many paths was
    # previously re-expanded on every path). Behavior-preserving: the
    # consumers (_format_call_graph in flow_tools and SummarizationPacker in
    # topdown_summarizer) already de-duplicate by id with a `seen` set, so the
    # flattened first-occurrence tree renders identically.
    calls_with_lines = analyzer._call_graph.get(component_id, [])
    for called_comp, _ in calls_with_lines:
        child_node = build_call_graph_with_source_recursive(
            analyzer, called_comp, max_depth - 1, visited, source_root
        )
        if child_node:
            node["calls"].append(child_node)

    return node
