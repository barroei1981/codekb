"""Refresh phase 5: rebuild the call graph from the merged component set."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from ...core.logging_utils import get_logger
from ...flow.member_references import (
    link_member_references,
    recorded_member_references,
    scoped_to,
)
from ..errors import RefreshFailed
from .paths import repo_relative_path

if TYPE_CHECKING:
    from ...core.models import Component, KnowledgeBase
    from .context import RefreshContext

logger = get_logger(__name__)


def step_rebuild_call_graph(ctx: RefreshContext) -> None:
    """Rebuild the call graph from the merged component set.

    Constructs the merged component set (preserved from unchanged files +
    freshly parsed from added/modified files), then invokes
    FlowAnalyzer.build_call_graph on the merged set. Persists the rebuilt
    call graph into the updated knowledge base.

    Emits a structured log line with merged_component_count, call_edges,
    and duration_s per Requirement 9.7.

    Raises:
        RefreshFailed: If call graph rebuild fails for any reason.
    """
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id, "REFRESHING", "rebuild_call_graph", "in_progress"
    )

    prior_kb = ctx._prior_kb
    plan = ctx._refresh_plan
    assert prior_kb is not None, "merge step must run before rebuild_call_graph"
    assert plan is not None, "merge step must produce a RefreshPlan"

    # ── Build merged component set ─────────────────────────────────────
    # Preserved: components from unchanged files (still in the prior KB)
    preserved_components = [
        c for c in prior_kb.components if c.id in plan.preserved_component_ids
    ]

    # Merged = preserved + freshly parsed
    merged_components = preserved_components + ctx._parsed_components

    # ── Rebase file paths to the refresh clone directory ───────────────
    # FlowAnalyzer.build_call_graph re-parses source files to extract call
    # edges. Components loaded from the prior KB may have absolute paths
    # pointing at the original clone directory (which no longer exists) or
    # relative paths. Freshly parsed components have relative paths. We
    # need all paths to resolve to actual files in the refresh clone.
    clone_dir = ctx._clone_dir
    assert clone_dir is not None, "clone step must set _clone_dir"

    for component in merged_components:
        fp = component.file_path
        # If the path is already absolute and inside the refresh clone, skip.
        if fp.is_absolute() and str(fp).startswith(str(clone_dir)):
            continue
        # Otherwise recover the repo-relative portion (shared with
        # _step_merge) and resolve it against the refresh clone directory.
        component.file_path = clone_dir / repo_relative_path(fp, ctx._source_cache_root())

    # ── Rebuild call graph ─────────────────────────────────────────────
    from ...catalog.component_catalog import ComponentCatalog, SimpleBusinessBehaviorAnalyzer
    from ...flow.flow_analyzer import FlowAnalyzer

    catalog = ComponentCatalog(
        SimpleBusinessBehaviorAnalyzer() if ctx._business_behavior_enabled else None
    )
    for component in merged_components:
        catalog.add_component(component)
    # One component per ID, as creation stores; parsed ones were added last, so they win.
    merged_components = catalog.get_all_components()
    ctx._merged_components = merged_components

    flow_analyzer = FlowAnalyzer(catalog)

    t0 = time.perf_counter()
    try:
        flow_analyzer.build_call_graph(merged_components)
    except Exception as exc:
        logger.error(
            "refresh.callgraph.failed",
            extra={
                "space_id": ctx.space_id,
                "merged_component_count": len(merged_components),
                "error": str(exc),
            },
        )
        raise RefreshFailed(
            step="rebuild_call_graph",
            reason="call_graph_build_failed",
            detail=f"FlowAnalyzer.build_call_graph failed: {exc}",
        )
    duration_s = round(time.perf_counter() - t0, 2)

    _link_members(ctx, prior_kb, merged_components, flow_analyzer._call_graph)

    # A call that only resolves now (a new or retargeted edge) has no prior edge to follow.
    ctx._widen_stale_callers(prior_kb.call_graph or {}, flow_analyzer._call_graph)

    # ── Persist rebuilt call graph into the KB ─────────────────────────
    # The call graph stored in the KB uses the format:
    #   { caller_id: [(callee_id, line_number), ...] }
    prior_kb.call_graph = flow_analyzer._call_graph

    # ── Backfill content hashes for the whole merged KB ────────────────
    # Freshly-parsed components already have hashes; this fills in the
    # preserved components from unchanged files — including legacy ones
    # (spaces analyzed before content_hash existed) — using their source in
    # the clone. After this refresh every persisted component has a hash, so
    # the next refresh gets full method-level change detection. At this point
    # merged-component paths are clone-absolute; clone_dir is passed as the
    # base only for any that are still relative.
    from ..content_hash import backfill_component_hashes

    backfilled = backfill_component_hashes(clone_dir, merged_components, overwrite=False)
    if backfilled:
        logger.info(
            "refresh.rebuild.hash_backfill",
            extra={"space_id": ctx.space_id, "backfilled": backfilled},
        )

    # ── Restore repo-relative file paths ───────────────────────────────
    # Rebased to absolute for FlowAnalyzer; revert so no clone path is persisted.
    for component in merged_components:
        fp = component.file_path
        if fp.is_absolute() and str(fp).startswith(str(clone_dir)):
            try:
                component.file_path = fp.relative_to(clone_dir)
            except ValueError:
                pass  # leave as-is if relative_to fails

    # Update the KB's component list to the merged set
    prior_kb.components = merged_components

    # Before summarization, whose low-relevance skip reads these tiers.
    ctx._score_business_relevance()

    # ── Compute metrics and log ────────────────────────────────────────
    call_edges = sum(len(calls) for calls in flow_analyzer._call_graph.values())

    ctx.codekb_service._update_pipeline_status(
        ctx.space_id,
        "REFRESHING",
        "rebuild_call_graph",
        "completed",
        extra={
            "merged_component_count": len(merged_components),
            "call_edges": call_edges,
            "duration_s": duration_s,
        },
    )

    logger.info(
        "refresh.callgraph.done",
        extra={
            "space_id": ctx.space_id,
            "merged_component_count": len(merged_components),
            "call_edges": call_edges,
            "duration_s": duration_s,
        },
    )


def _link_members(
    ctx: RefreshContext,
    prior_kb: KnowledgeBase,
    merged_components: list[Component],
    call_graph: dict[str, Any],
) -> None:
    """Resolve every member reference again: a member added or removed changes all of them."""
    preserved_ids = ctx._refresh_plan.preserved_component_ids if ctx._refresh_plan else set()
    references = [
        *recorded_member_references(prior_kb.analysis_metadata, preserved_ids),
        *ctx._parsed_member_references,
    ]
    link_member_references(
        prior_kb.analysis_metadata,
        merged_components,
        call_graph,
        scoped_to(references, merged_components),
    )


def reachable_within(graph: dict[str, Any], roots: frozenset[str], max_hops: int) -> set[str]:
    """Nodes reachable from roots in at most max_hops edges, roots excluded."""
    visited: set[str] = set(roots)
    frontier = list(roots)
    for _ in range(max_hops):
        next_frontier: list[str] = []
        for node in frontier:
            for edge in graph.get(node, ()):
                neighbor = edge[0] if isinstance(edge, (tuple, list)) else edge
                if neighbor not in visited:
                    visited.add(neighbor)
                    next_frontier.append(neighbor)
        if not next_frontier:
            break
        frontier = next_frontier
    return visited - roots


def build_reverse_call_graph(
    call_graph: dict[str, Any],
) -> dict[str, list[str]]:
    """Build a reverse call graph from the prior KB's forward call graph.

    The forward call graph maps caller_id -> list of (callee_id, line_number)
    tuples (or plain callee_id strings in older formats). The reverse call
    graph maps callee_id -> list of caller_ids.

    Args:
        call_graph: The forward call graph from the prior KB.

    Returns:
        A reverse call graph mapping callee_id to list of caller_ids.
    """
    reverse: dict[str, list[str]] = {}
    for caller_id, calls in call_graph.items():
        for call in calls:
            # Handle both tuple/list format (callee_id, line_number)
            # and plain string format
            if isinstance(call, (tuple, list)):
                callee_id = call[0]
            else:
                callee_id = call
            reverse.setdefault(callee_id, []).append(caller_id)
    return reverse
