"""Refresh phase 4: merge the re-parsed components into the prior knowledge base."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

from ...core.logging_utils import get_logger
from ...core.models import ChangeType, RefreshPlan
from ..errors import RefreshFailed
from .call_graph import build_reverse_call_graph
from .paths import repo_relative_path

if TYPE_CHECKING:
    from .context import RefreshContext

logger = get_logger(__name__)


def step_merge(ctx: RefreshContext) -> None:
    """Merge preserved components with freshly parsed components and compute stale callers.

    This step:
      1. Loads the prior knowledge base from S3.
      2. Classifies all prior KB files as unchanged (those not in the diff).
      3. Computes preserved_component_ids (components from unchanged files).
      4. Computes evicted_component_ids (components from removed + modified files).
      5. Builds the reverse call graph from the prior KB's call graph.
      6. Computes stale_caller_ids: preserved callers within a prompt's call depth
         of a changed or removed function.
      7. Builds the complete RefreshPlan.

    Raises:
        RefreshFailed: If the prior KB cannot be loaded or merge invariants are violated.
    """
    ctx.codekb_service._update_pipeline_status(ctx.space_id, "REFRESHING", "merge", "in_progress")

    # ── Load prior knowledge base ──────────────────────────────────────
    # The reconciling path needs the prior KB's languages before file
    # selection, so it loads it and hands the object over rather than importing
    # the same bytes twice. Merge works from exactly the KB it would have read.
    prior_kb = ctx._preloaded_prior_kb
    if prior_kb is None:
        try:
            prior_kb = ctx.kb_manager.import_knowledge_base(ctx.space_id)
        except Exception as exc:
            logger.error(
                "refresh.merge.kb_load_failed",
                extra={"space_id": ctx.space_id, "error": str(exc)},
            )
            raise RefreshFailed(
                step="merge",
                reason="kb_load_failed",
                detail=f"Failed to load prior knowledge base: {exc}",
            )

    if prior_kb is None:
        raise RefreshFailed(
            step="merge",
            reason="kb_not_found",
            detail="Prior knowledge base not found in S3.",
        )

    ctx._prior_kb = prior_kb

    # ── Classify files ─────────────────────────────────────────────────
    # Files reported by git diff
    added_files: frozenset[str] = frozenset(
        fc.path for fc in ctx._file_changes if fc.change_type == ChangeType.ADDED
    )
    modified_files: frozenset[str] = frozenset(
        fc.path for fc in ctx._file_changes if fc.change_type == ChangeType.MODIFIED
    )
    removed_files: frozenset[str] = frozenset(
        fc.path for fc in ctx._file_changes if fc.change_type == ChangeType.REMOVED
    )

    source_cache_root = ctx._source_cache_root()

    # All files that were in the prior KB (derive from component file_paths).
    # Prior components carry absolute paths under the source cache root, so
    # normalize to repo-relative to compare against the git-diff paths below.
    prior_files: set[str] = {
        str(repo_relative_path(c.file_path, source_cache_root)) for c in prior_kb.components
    }

    # Changed files (union of all diff-reported files)
    changed_files = added_files | modified_files | removed_files

    # Unchanged files: files in the prior KB that are NOT in the diff
    # Note: added_files are new and were NOT in the prior KB, so they
    # should not appear in unchanged_files.
    unchanged_files: frozenset[str] = frozenset(
        f for f in prior_files if f not in changed_files
    )

    # ── Compute component ID sets ─────────────────────────────────────
    # Build a mapping from file_path -> list of component IDs in the prior KB
    prior_components_by_file: dict[str, list[str]] = {}
    for comp in prior_kb.components:
        file_key = str(repo_relative_path(comp.file_path, source_cache_root))
        prior_components_by_file.setdefault(file_key, []).append(comp.id)

    # Preserved: components from unchanged files
    preserved_component_ids: frozenset[str] = frozenset(
        comp_id
        for file_path in unchanged_files
        for comp_id in prior_components_by_file.get(file_path, [])
    )

    # Evicted: components from removed + modified files (their old versions are gone)
    evicted_component_ids: frozenset[str] = frozenset(
        comp_id
        for file_path in (removed_files | modified_files)
        for comp_id in prior_components_by_file.get(file_path, [])
    )

    # Vectors to delete: evicted components that won't be replaced by fresh parses
    # For modified files, some component IDs may reappear in the fresh parse
    # (same function name in the same file). Those will be upserted, not deleted.
    freshly_parsed_ids: frozenset[str] = frozenset(c.id for c in ctx._parsed_components)
    vectors_to_delete: frozenset[str] = frozenset(
        cid for cid in evicted_component_ids if cid not in freshly_parsed_ids
    )

    # ── Method-level change detection ──────────────────────────────────
    # A freshly-parsed component whose source hash matches its prior hash did
    # NOT actually change — only a sibling in the same file did — so we keep
    # its existing description and vector instead of re-summarizing it. A
    # missing prior hash (legacy space analyzed before this feature) is
    # treated conservatively as "changed".
    prior_by_id = {c.id: c for c in prior_kb.components}
    ctx._prior_tiers = {
        c.id: c.business_behavior.business_relevance_tier for c in prior_kb.components
    }
    truly_changed: set[str] = set()
    hash_preserved: set[str] = set()
    for comp in ctx._parsed_components:
        prior = prior_by_id.get(comp.id)
        prior_hash = prior.content_hash if prior is not None else None
        if prior is not None and prior_hash and comp.content_hash == prior_hash:
            hash_preserved.add(comp.id)
            # Carry the prior AI description forward so stage_kb persists it
            # and the component is neither re-summarized nor re-embedded.
            comp.business_behavior = prior.business_behavior
        else:
            truly_changed.add(comp.id)

    # Changed component IDs: only freshly-parsed components that actually changed.
    changed_component_ids: frozenset[str] = frozenset(truly_changed)

    # ── Build reverse call graph from prior KB ─────────────────────────
    prior_reverse_call_graph = build_reverse_call_graph(prior_kb.call_graph)

    # ── Compute stale callers via BFS ──────────────────────────────────
    # Seed the closure ONLY from components that are actually summarized —
    # functions and methods. Non-callable components (classes, interfaces,
    # enums, fields) are parsed and stored but never summarized (the call
    # graph and the summarizer only cover FUNCTION/METHOD), so they carry no
    # description that a caller could reference. A class or field changing —
    # e.g. adding seed data to a list field, or a class annotation — must
    # therefore NOT cascade into re-summarizing everything that uses it.
    #
    # A caller becomes stale only because a *callee's description* it saw
    # changed; only callables have descriptions, so only changed/removed
    # callables can make a caller stale.
    #
    # Candidate callers include both unchanged-file components AND
    # hash-preserved components in changed files: any caller of a changed
    # callable may hold a now-stale description and should be re-summarized,
    # regardless of whether its own file changed.
    from ...core.models import ComponentType

    callable_types = (ComponentType.FUNCTION, ComponentType.METHOD)
    changed_callables: frozenset[str] = frozenset(
        c.id
        for c in ctx._parsed_components
        if c.id in truly_changed and c.type in callable_types
    )
    removed_callables: frozenset[str] = frozenset(
        cid
        for cid in vectors_to_delete
        if prior_by_id.get(cid) is not None and prior_by_id[cid].type in callable_types
    )
    ctx._removed_callables = removed_callables
    seed: frozenset[str] = changed_callables | removed_callables
    stale_candidates: frozenset[str] = preserved_component_ids | frozenset(hash_preserved)
    ctx._stale_candidates = stale_candidates

    # Callers further up never had the changed code in their prompt, so their text still holds.
    stale_caller_ids = frozenset(
        ctx._reachable_within(prior_reverse_call_graph, seed, ctx._prompt_hops())
        & stale_candidates
    )

    # ── Build RefreshPlan ──────────────────────────────────────────────
    # RefreshPlan.__post_init__ validates disjointness invariants and will
    # raise RefreshFailed(step="merge", reason="invariant_violation") if violated.
    plan = RefreshPlan(
        added_files=added_files,
        modified_files=modified_files,
        removed_files=removed_files,
        unchanged_files=unchanged_files,
        preserved_component_ids=preserved_component_ids,
        evicted_component_ids=evicted_component_ids,
        vectors_to_delete=vectors_to_delete,
        stale_caller_ids=stale_caller_ids,
        # Only functions and methods are summarized, as at creation.
        changed_component_ids=changed_callables,
    )

    ctx._refresh_plan = plan

    # ── Write status and log ───────────────────────────────────────────
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id,
        "REFRESHING",
        "merge",
        "completed",
        extra={
            "preserved_components": len(preserved_component_ids),
            "evicted_components": len(evicted_component_ids),
            "vectors_to_delete": len(vectors_to_delete),
            "stale_callers": len(stale_caller_ids),
            "changed_components": len(changed_component_ids),
            "changed_callables": len(changed_callables),
            "hash_preserved_components": len(hash_preserved),
            "unchanged_files": len(unchanged_files),
            # Back-patch the refresh_diff summary now that the prior KB is
            # loaded and the unchanged-file count is known (it was written
            # as 0 by _step_refresh_diff, which runs before the KB load).
            # Language-upgrade files and part-related Dart files are counted apart
            # from the diff's own added and modified counts: the commit range did not
            # add or modify them, so folding them in would inflate those figures.
            "refresh_diff": {
                "added_files": len(added_files - ctx._injected_added_paths),
                "added_files_for_new_languages": len(added_files & ctx._injected_added_paths),
                "modified_files": len(modified_files - ctx._injected_part_paths),
                "modified_files_for_part_libraries": len(
                    modified_files & ctx._injected_part_paths
                ),
                "removed_files": len(removed_files),
                "unchanged_files": len(unchanged_files),
                "total_changed_files": len(added_files - ctx._injected_added_paths)
                + len(modified_files - ctx._injected_part_paths)
                + len(removed_files),
            },
        },
    )

    logger.info(
        "refresh.caller_closure.done",
        extra={
            "space_id": ctx.space_id,
            "preserved_components": len(preserved_component_ids),
            "evicted_components": len(evicted_component_ids),
            "vectors_to_delete": len(vectors_to_delete),
            "stale_callers": len(stale_caller_ids),
            "changed_components": len(changed_component_ids),
            "changed_callables": len(changed_callables),
            "hash_preserved_components": len(hash_preserved),
            "unchanged_files": len(unchanged_files),
            "components_to_summarize": len(plan.components_to_summarize()),
        },
    )


def widen_stale_callers(
    ctx: RefreshContext, prior_call_graph: dict[str, Any], new_call_graph: dict[str, Any]
) -> None:
    """Re-plan stale callers over the prior and rebuilt call graphs together."""
    plan = ctx._refresh_plan
    assert plan is not None, "merge step must produce a RefreshPlan"
    reverse = build_reverse_call_graph(prior_call_graph)
    for callee, callers in build_reverse_call_graph(new_call_graph).items():
        reverse.setdefault(callee, []).extend(callers)
    seed = plan.changed_component_ids | ctx._removed_callables
    stale = frozenset(
        ctx._reachable_within(reverse, seed, ctx._prompt_hops()) & ctx._stale_candidates
    )
    added = stale - plan.stale_caller_ids
    if not added:
        return
    ctx._refresh_plan = dataclasses.replace(
        plan, stale_caller_ids=plan.stale_caller_ids | added
    )
    logger.info(
        "refresh.caller_closure.widened",
        extra={"space_id": ctx.space_id, "added_stale_callers": len(added)},
    )


def rebase_merged_paths(ctx: RefreshContext, *, to_absolute: bool) -> None:
    """Rebase merged-component file paths between repo-relative and clone-absolute.

    The refresh keeps paths repo-relative between steps, but reading source
    off disk (for summarization) and re-parsing require absolute paths under
    the refresh clone directory. This toggles the merged components between
    the two representations in place.

    Args:
        to_absolute: When True, resolve relative paths against the clone dir.
            When False, strip the clone dir back off to restore relative paths.
    """
    clone_dir = ctx._clone_dir
    prior_kb = ctx._prior_kb
    if clone_dir is None or prior_kb is None:
        return
    for component in prior_kb.components:
        fp = component.file_path
        if to_absolute:
            if not fp.is_absolute():
                component.file_path = clone_dir / fp
        else:
            if fp.is_absolute() and str(fp).startswith(str(clone_dir)):
                try:
                    component.file_path = fp.relative_to(clone_dir)
                except ValueError:
                    pass


def inject_merged_context(ctx: RefreshContext) -> None:
    """Inject an AnalysisContext built from the merged KB into the service cache.

    Makes the merged knowledge base (rebuilt call graph + freshly parsed
    components) the context that codekb_service._load_context() returns for this
    Space, so the summarizer operates on the new set rather than the
    not-yet-swapped canonical KB. Rebases component paths to clone-absolute
    first so source reads resolve on disk.
    """
    prior_kb = ctx._prior_kb
    assert prior_kb is not None, "merge step must load prior KB"
    rebase_merged_paths(ctx, to_absolute=True)
    # The heuristic analyzer fills descriptions in place, and stage_kb persists them.
    merged_context = ctx.codekb_service.orchestrator._initialize_context(
        prior_kb, business_behavior_enabled=ctx._business_behavior_enabled
    )
    # Most recently used, so other spaces' loads don't evict it mid-refresh.
    with ctx.codekb_service._context_cache_lock:
        ctx.codekb_service._context_cache[ctx.space_id] = merged_context
        ctx.codekb_service._context_cache.move_to_end(ctx.space_id)
