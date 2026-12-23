"""Refresh phase 8: drop the read caches, mark overviews stale and write the final status."""

from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING, Any

from ...core.logging_utils import get_logger
from ...core.models import RefreshResult

if TYPE_CHECKING:
    from .context import RefreshContext

logger = get_logger(__name__)


def drop_read_caches(ctx: RefreshContext) -> Exception | None:
    """Clear the cached code list and local source; the error, or None on success."""
    try:
        ctx.codekb_service.invalidate_context(ctx.space_id)
        # Drop the stale local source extraction so the agent re-downloads
        # the refreshed source.tar.gz on its next read.
        ctx.codekb_service.source_provider.invalidate(ctx.space_id)
    except Exception as exc:
        logger.warning(
            "refresh.invalidate_caches.failed",
            extra={"space_id": ctx.space_id, "error": str(exc)},
        )
        return exc
    return None


def step_invalidate_caches(ctx: RefreshContext) -> None:
    """Invalidate the per-Space agent context cache and stale local source.

    Clears two caches so subsequent agent queries reflect the refreshed Space:
      1. codekb_service.invalidate_context(space_id) — the in-memory KB/catalog context.
      2. The on-disk source extraction at <cache_root>/<space_id> — the
         agent's read_source_file/list_source_files tools serve files from
         there via ensure_source_local(), which short-circuits when the
         directory already exists and would otherwise keep returning the
         pre-refresh source tree (e.g. a method deleted this refresh would
         still appear in source reads even though the KB and vectors are
         correct). Removing it forces a fresh re-download of the updated
         source.tar.gz on next access.

    commit_kb already cleared both right after the swap; this step retries
    only if that failed. Non-fatal on failure.
    """
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id, "REFRESHING", "invalidate_caches", "in_progress"
    )

    # Clearing again would discard a source a reader already re-downloaded.
    error = None if ctx._caches_dropped else drop_read_caches(ctx)
    if error:
        ctx.codekb_service._update_pipeline_status(
            ctx.space_id,
            "REFRESHING",
            "invalidate_caches",
            "completed_with_errors",
            extra={"error": str(error)},
        )
        return

    ctx.codekb_service._update_pipeline_status(
        ctx.space_id, "REFRESHING", "invalidate_caches", "completed"
    )

    logger.info(
        "refresh.invalidate_caches.done",
        extra={"space_id": ctx.space_id},
    )


def step_mark_overviews_stale(ctx: RefreshContext) -> None:
    """Mark all existing overview documents as stale.

    Sets stale=true on each overview doc entry and sets
    overview_status="STALE". Preserves all other fields.
    Non-fatal on failure.

    Also writes the final READY status with all result data.
    """
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id, "REFRESHING", "mark_overviews_stale", "in_progress"
    )

    try:
        # Read current status to get overview docs
        current_status = ctx.codekb_service._read_status(ctx.space_id) or {}
        overview_docs = current_status.get("space_overview_docs", [])

        if overview_docs:
            # Mark each doc as stale, preserving all other fields
            for doc in overview_docs:
                doc["stale"] = True

            # Write back with overview_status = "STALE"
            current_status["space_overview_docs"] = overview_docs
            current_status["overview_status"] = "STALE"
            ctx.codekb_service._write_status(ctx.space_id, current_status)

            logger.info(
                "refresh.mark_overviews_stale.done",
                extra={
                    "space_id": ctx.space_id,
                    "docs_marked_stale": len(overview_docs),
                },
            )
        else:
            logger.info(
                "refresh.mark_overviews_stale.no_docs",
                extra={"space_id": ctx.space_id},
            )

    except Exception as exc:
        logger.warning(
            "refresh.mark_overviews_stale.failed",
            extra={"space_id": ctx.space_id, "error": str(exc)},
        )
        ctx.codekb_service._update_pipeline_status(
            ctx.space_id,
            "REFRESHING",
            "mark_overviews_stale",
            "completed_with_errors",
            extra={"error": str(exc)},
        )
        # Fall through to write final READY status anyway

    # Write the final READY status with all result data
    plan = ctx._refresh_plan
    prior_kb = ctx._prior_kb
    assert plan is not None
    assert prior_kb is not None

    from datetime import datetime, timezone

    component_count = len(prior_kb.components)
    languages = sorted(
        {c.language for c in prior_kb.components if hasattr(c, "language") and c.language}
    )
    vector_count = ctx._vector_count()

    # Surface ALL recorded refresh errors, not just vector-delete failures.
    # _refresh_errors carries step-keyed messages (e.g. "kb_swap",
    # "vector_deletes"); _vector_errors carries the raw failed-delete
    # component IDs. Combine both into a flat list of human-readable strings.
    refresh_errors_out: list[str] = [
        f"{step}: {detail}" for step, detail in ctx._refresh_errors.items()
    ]
    for failed_id in ctx._vector_errors:
        entry = f"vector_delete_failed: {failed_id}"
        if entry not in refresh_errors_out:
            refresh_errors_out.append(entry)

    final_extra: dict[str, Any] = {
        "component_count": component_count,
        "vector_count": vector_count,
        "languages": languages,
        "git_commit_hash": ctx._new_commit_hash,
        "refresh_completed_at": datetime.now(timezone.utc).isoformat(),
        "refresh_errors": refresh_errors_out,
        # Older refresh code set this on stopped-early runs.
        "refresh_warning": None,
        "refresh_result": ctx._result(time.perf_counter() - ctx._started_at).to_dict(),
    }

    # One token entry per refresh of a new commit, even at zero tokens; a same-commit
    # refresh ends in _finish_unchanged and shows only in the run history.
    run_usage = ctx._refresh_token_usage or {
        "by_model": {},
        "totals": {"input": 0, "output": 0, "total": 0},
    }
    current = ctx.codekb_service._read_status(ctx.space_id) or {}
    token_usage = current.get("token_usage") or {}
    prior_refresh = token_usage.get("space_refresh") or {}
    commit_short = (ctx._new_commit_hash or "")[:7]
    token_usage["space_refresh"] = ctx.codekb_service._record_recurring_usage(
        prior_refresh,
        run_usage,
        trigger=commit_short or "refresh",
        extra={
            "git_commit_hash": ctx._new_commit_hash,
            "components_reprocessed": len(plan.components_to_summarize()),
        },
    )
    final_extra["token_usage"] = token_usage
    final_extra["bedrock_model"] = ctx.codekb_service._model_metadata(ctx._refresh_region)
    link_count = prior_kb.analysis_metadata.get("skipped_link_count", 0)
    if link_count or "skipped_link_count" in current:
        final_extra["skipped_link_count"] = link_count

    ctx.codekb_service._update_pipeline_status(
        ctx.space_id,
        "READY",
        "mark_overviews_stale",
        "completed",
        extra=final_extra,
    )
    ctx.codekb_service.history.append(
        ctx.space_id,
        "refresh",
        uuid.uuid4().hex,
        prior_kb,
        current.get("statistics") or {},
        ctx._new_commit_hash,
    )


def finish_unchanged(ctx: RefreshContext) -> None:
    """End READY at the same commit, writing nothing but the run's completion."""
    from datetime import datetime, timezone

    logger.info(
        "refresh.unchanged",
        extra={"space_id": ctx.space_id, "git_commit_hash": ctx._new_commit_hash},
    )
    # Its own step, so the run history shows the refresh ran and found nothing to do.
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id,
        "READY",
        "unchanged",
        "completed",
        extra={
            "refresh_completed_at": datetime.now(timezone.utc).isoformat(),
            "refresh_errors": [],
            # Older refresh code set this on stopped-early runs.
            "refresh_warning": None,
            # Zeros, so the last refresh's numbers don't stay on screen.
            "refresh_result": ctx._result(time.perf_counter() - ctx._started_at).to_dict(),
        },
        refresh_run=True,
    )


def result(ctx: RefreshContext, duration_s: float) -> RefreshResult:
    """The run's file, component and vector counts; zeros before a plan exists."""
    plan = ctx._refresh_plan
    injected = ctx._injected_added_paths
    return RefreshResult(
        # The diff's own added files; files injected for a newly readable
        # language are reported in their own field rather than folded in.
        files_added=len(plan.added_files - injected) if plan else 0,
        files_added_for_new_languages=len(plan.added_files & injected) if plan else 0,
        # The diff's own modified files; part files reprocessed because a
        # split library's parent changed are reported in their own field
        # rather than folded in.
        files_modified=len(plan.modified_files - ctx._injected_part_paths) if plan else 0,
        files_modified_for_part_libraries=len(plan.modified_files & ctx._injected_part_paths)
        if plan
        else 0,
        files_removed=len(plan.removed_files) if plan else 0,
        files_unchanged=len(plan.unchanged_files) if plan else 0,
        # Not a skip and not a failure: the user's own generated-file
        # patterns kept these out of the run, the way they keep them out
        # of a full index.
        files_excluded_generated=sum(ctx._generated_files_excluded.values()),
        components_added=len(plan.changed_component_ids - plan.evicted_component_ids)
        if plan
        else 0,
        components_removed=len(plan.vectors_to_delete) if plan else 0,
        components_reprocessed=len(plan.components_to_summarize()) if plan else 0,
        vectors_upserted=ctx._vectors_upserted,
        vectors_deleted=ctx._vectors_deleted,
        vector_errors=ctx._vector_errors,
        duration_s=round(duration_s, 2),
    )
