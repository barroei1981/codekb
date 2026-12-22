"""The state each refresh phase leaves for the phases after it, as JSON for a resume checkpoint.

Only phases whose result cannot be recomputed locally are persisted. The clone, the prior-commit
fetch, the diff and the language-set comparison are deterministic at the recorded commit and are
simply run again.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .context import RefreshContext


def _capture_parse_changed(ctx: RefreshContext) -> dict[str, Any]:
    return {
        "parsed_components": [component.to_dict() for component in ctx._parsed_components],
        "parse_failure_reports": [report.to_dict() for report in ctx._parse_failure_reports],
        "parse_dropped_paths": sorted(ctx._parse_dropped_paths),
        "injected_added_paths": sorted(ctx._injected_added_paths),
        "injected_part_paths": sorted(ctx._injected_part_paths),
        "file_changes": [change.to_dict() for change in ctx._file_changes],
        "generated_files_excluded": ctx._generated_files_excluded,
        "generated_file_paths_excluded": sorted(ctx._generated_file_paths_excluded),
    }


def _capture_merge(ctx: RefreshContext) -> dict[str, Any]:
    assert ctx._refresh_plan is not None
    return {
        "refresh_plan": ctx._refresh_plan.to_dict(),
        "stale_candidates": sorted(ctx._stale_candidates),
        "removed_callables": sorted(ctx._removed_callables),
        "prior_tiers": ctx._prior_tiers,
        # The merge hands unchanged-hash components their prior description block.
        "parsed_components": [component.to_dict() for component in ctx._parsed_components],
    }


def _capture_rebuild_call_graph(ctx: RefreshContext) -> dict[str, Any]:
    assert ctx._prior_kb is not None and ctx._refresh_plan is not None
    return {
        "merged_components": [component.to_dict() for component in ctx._merged_components],
        "call_graph": ctx._prior_kb.call_graph,
        "refresh_plan": ctx._refresh_plan.to_dict(),
        "promoted_ids": sorted(ctx._promoted_ids),
        "demoted_ids": sorted(ctx._demoted_ids),
    }


def _capture_summarize_changed(ctx: RefreshContext) -> dict[str, Any]:
    assert ctx._refresh_plan is not None
    return {
        "refresh_plan": ctx._refresh_plan.to_dict(),
        "summarization_skipped": ctx._summarization_skipped,
        "token_usage": ctx._refresh_token_usage,
        "region": ctx._refresh_region,
        "summarized_descriptions": ctx._summarized_descriptions,
    }


def _capture_vector_deletes(ctx: RefreshContext) -> dict[str, Any]:
    return {
        "demoted_with_vectors": sorted(ctx._demoted_with_vectors),
        "vectors_deleted": ctx._vectors_deleted,
        "vector_errors": ctx._vector_errors,
        "refresh_errors": ctx._refresh_errors,
    }


def _capture_commit_kb(ctx: RefreshContext) -> dict[str, Any]:
    return {"caches_dropped": ctx._caches_dropped}


_CAPTURES: dict[str, Callable[[RefreshContext], dict[str, Any]]] = {
    "parse_changed": _capture_parse_changed,
    "merge": _capture_merge,
    "rebuild_call_graph": _capture_rebuild_call_graph,
    "summarize_changed": _capture_summarize_changed,
    "vector_deletes": _capture_vector_deletes,
    "commit_kb": _capture_commit_kb,
}


def capture(phase: str, ctx: RefreshContext) -> dict[str, Any] | None:
    """The outputs of a just completed phase, or None for a phase that has none to keep."""
    capture_phase = _CAPTURES.get(phase)
    return capture_phase(ctx) if capture_phase is not None else None
