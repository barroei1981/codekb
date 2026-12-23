"""Refresh phase 7: stage the knowledge base, delete stale vectors, commit the swap."""

from __future__ import annotations

import tarfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...core.link_resolver import is_unsafe_link_member
from ...core.codekb_ignore import ignore_status_fields
from ...core.language_patterns import applied_pattern_fields
from ...core.logging_utils import get_logger
from ...core.models import ChangeType
from ...flow.flow_analyzer import CALL_GRAPH_VERSION
from ..errors import RefreshFailed
from .finalize import drop_read_caches

if TYPE_CHECKING:
    from ...core.models import KnowledgeBase
    from .context import RefreshContext

logger = get_logger(__name__)


def step_stage_kb(ctx: RefreshContext) -> None:
    """Write knowledge_base.json.staging and source.tar.gz.staging to S3.

    Creates a tarball of the freshly cloned source tree and serializes
    the merged knowledge base, then writes both to staging keys via
    KnowledgeBaseManager._write_staging_kb.

    Raises:
        RefreshFailed: If staging writes fail.
    """
    ctx.codekb_service._update_pipeline_status(ctx.space_id, "REFRESHING", "stage_kb", "in_progress")

    prior_kb = ctx._prior_kb
    clone_dir = ctx._clone_dir
    assert prior_kb is not None, "merge step must load prior KB"
    assert clone_dir is not None, "clone step must set _clone_dir"

    # The staged KB is built from the prior one, so without this its analysis
    # metadata would describe the previous run. Rows for files this run
    # reparsed or removed are superseded; every other prior row still holds.
    from ..analysis_metadata import merge_parse_failure_metadata

    superseded = {
        fc.path
        for fc in ctx._file_changes
        if fc.change_type in (ChangeType.ADDED, ChangeType.MODIFIED, ChangeType.REMOVED)
    }
    if not isinstance(prior_kb.analysis_metadata, dict):
        prior_kb.analysis_metadata = {}
    prior_kb.analysis_metadata.update(
        merge_parse_failure_metadata(
            prior_kb.analysis_metadata,
            ctx._parse_failure_reports,
            superseded,
        )
    )

    # Ungrouped Dart part relationships travel the same way, as plain data.
    # Replaced outright rather than merged: the qualifier was built over the
    # whole clone, so its records describe the committed tree completely.
    if ctx._dart_qualifier is not None:
        from ..code_analyzer import DART_UNRESOLVED_PARTS_KEY

        prior_kb.analysis_metadata[DART_UNRESOLVED_PARTS_KEY] = [
            record.to_dict() for record in ctx._dart_qualifier.unresolved_records
        ]

    # The prior totals describe the previous commit.
    try:
        prior_kb.analysis_metadata.update(
            ctx._whole_tree_totals(clone_dir, prior_kb.components)
        )
    except Exception as exc:
        logger.warning(
            "refresh.stage_kb.totals_failed",
            extra={"space_id": ctx.space_id, "error": str(exc)},
        )

    # Serialize the merged KB to dict
    kb_data = prior_kb.to_dict()

    # Store paths under the durable source root, as creation does; some readers open them as-is.
    source_root = ctx.codekb_service.source_provider.cache_path(ctx.space_id)
    for comp_data in kb_data["components"]:
        fp = Path(comp_data["file_path"])
        if fp.is_absolute():
            try:
                fp = fp.relative_to(clone_dir)
            except ValueError:
                continue
        comp_data["file_path"] = str(source_root / fp)

    # Add export metadata
    from datetime import datetime, timezone

    kb_data["export_metadata"] = {
        "export_timestamp": datetime.now(timezone.utc).isoformat(),
        "exporter_version": "1.0",
        "refresh": True,
    }

    # Create source tarball from the clone directory
    archive_path = clone_dir.parent / f"{ctx.space_id}-refresh-source.tar.gz"
    try:
        with tarfile.open(archive_path, "w:gz") as tar:
            # Exclude .git as creation does: its config can hold the clone token.
            tar.add(
                clone_dir,
                arcname=".",
                filter=lambda ti: None
                if ctx._is_git_dir_member(ti.name) or is_unsafe_link_member(clone_dir, ti)
                else ti,
            )
        source_archive_bytes = archive_path.read_bytes()
    except Exception as exc:
        logger.error(
            "refresh.stage_kb.tarball_failed",
            extra={"space_id": ctx.space_id, "error": str(exc)},
        )
        raise RefreshFailed(
            step="stage_kb",
            reason="tarball_creation_failed",
            detail=f"Failed to create source tarball: {exc}",
        )
    finally:
        archive_path.unlink(missing_ok=True)

    # Write both staging artifacts to S3
    try:
        ctx.kb_manager._write_staging_kb(ctx.space_id, kb_data, source_archive_bytes)
    except Exception as exc:
        logger.error(
            "refresh.stage_kb.write_failed",
            extra={"space_id": ctx.space_id, "error": str(exc)},
        )
        raise RefreshFailed(
            step="stage_kb",
            reason="staging_write_failed",
            detail=f"Failed to write staging artifacts to S3: {exc}",
        )

    ctx.codekb_service._update_pipeline_status(ctx.space_id, "REFRESHING", "stage_kb", "completed")

    logger.info(
        "refresh.stage_kb.done",
        extra={
            "space_id": ctx.space_id,
            "kb_components": len(prior_kb.components),
            "source_bytes": len(source_archive_bytes),
        },
    )


def demoted_vectors(ctx: RefreshContext) -> frozenset[str]:
    """The demoted components that have a vector to delete."""
    if not ctx._demoted_ids:
        return frozenset()
    try:
        return frozenset(ctx.vectors_client.get_descriptions(sorted(ctx._demoted_ids)))
    except Exception as exc:
        # Non-fatal like a failed delete: a leftover is an extra search hit, not a gap.
        logger.warning(
            "refresh.vector_deletes.demoted_lookup_failed",
            extra={"space_id": ctx.space_id, "error": str(exc)},
        )
        ctx._refresh_errors["demoted_vectors"] = (
            f"Could not check {len(ctx._demoted_ids)} low relevance function(s) "
            f"for descriptions to remove: {exc}"
        )
        return frozenset()


def step_vector_deletes(ctx: RefreshContext) -> None:
    """Delete vectors for removed and demoted components. Partial failures are non-fatal.

    Per Req 7 AC 4, delete failures do not fail the refresh. Failed
    component IDs are recorded in refresh_errors and the step is marked
    completed_with_errors.
    """
    plan = ctx._refresh_plan
    assert plan is not None

    ctx._demoted_with_vectors = demoted_vectors(ctx)
    to_delete = plan.vectors_to_delete | ctx._demoted_with_vectors
    if not to_delete:
        ctx.codekb_service._update_pipeline_status(
            ctx.space_id,
            "REFRESHING",
            "vector_deletes",
            "completed",
            extra={"deletes": 0, "errors": 0},
        )
        return

    ctx.codekb_service._update_pipeline_status(
        ctx.space_id, "REFRESHING", "vector_deletes", "in_progress"
    )

    delete_errors: list[str] = []
    delete_count = 0

    for component_id in to_delete:
        try:
            ctx.vectors_client.delete_vector(component_id)
            delete_count += 1
        except Exception as exc:
            delete_errors.append(component_id)
            logger.warning(
                "refresh.vector_deletes.partial_failure",
                extra={
                    "space_id": ctx.space_id,
                    "component_id": component_id,
                    "error": str(exc),
                },
            )

    ctx._vectors_deleted = delete_count
    ctx._vector_errors = delete_errors

    step_status = "completed_with_errors" if delete_errors else "completed"
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id,
        "REFRESHING",
        "vector_deletes",
        step_status,
        extra={
            "deletes": delete_count,
            "errors": len(delete_errors),
            "failed_component_ids": delete_errors,
        },
    )

    if delete_errors:
        ctx._refresh_errors["vector_deletes"] = (
            f"{len(delete_errors)} vector deletes failed: {delete_errors[:10]}"
        )

    logger.info(
        "refresh.vectors.done",
        extra={
            "space_id": ctx.space_id,
            "upserts": ctx._vectors_upserted,
            "deletes": delete_count,
            "errors": len(delete_errors),
        },
    )


def step_commit_kb(ctx: RefreshContext) -> None:
    """Swap staging artifacts into canonical locations.

    Calls _commit_staging_kb which performs:
      1. CopyObject source.tar.gz.staging -> source.tar.gz
      2. CopyObject knowledge_base.json.staging -> knowledge_base.json
      3. Delete staging keys (best-effort)

    Either swap failing raises; git_commit_hash is still the prior commit, so
    the next refresh repeats the same diff and swaps again.

    Clears the cached code list and local source right after the swap. Also
    computes and stores component_count, vector_count, languages and statistics
    in status.json before writing the terminal status.

    Raises:
        RefreshFailed: If either CopyObject fails.
    """
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id, "REFRESHING", "commit_kb", "in_progress"
    )

    try:
        result = ctx.kb_manager._commit_staging_kb(ctx.space_id)
    except Exception as exc:
        logger.error(
            "refresh.commit_kb.source_swap_failed",
            extra={"space_id": ctx.space_id, "error": str(exc)},
        )
        raise RefreshFailed(
            step="commit_kb",
            reason="source_swap_failed",
            detail=f"CopyObject for source.tar.gz failed: {exc}",
        )

    if not result.success:
        logger.error(
            "refresh.commit_kb.kb_swap_failed",
            extra={
                "space_id": ctx.space_id,
                "refresh_errors": result.refresh_errors,
            },
        )
        raise RefreshFailed(
            step="commit_kb",
            reason="kb_swap_failed",
            detail="; ".join(result.refresh_errors.values()),
        )
    ctx._kb_committed = True
    # Right after the swap, so the code list and source switch together.
    ctx._caches_dropped = drop_read_caches(ctx) is None

    # Compute final status counters
    prior_kb = ctx._prior_kb
    plan = ctx._refresh_plan
    assert prior_kb is not None
    assert plan is not None

    component_count = len(prior_kb.components)
    languages = sorted(
        {c.language for c in prior_kb.components if hasattr(c, "language") and c.language}
    )

    vector_count = ctx._vector_count()

    extra: dict[str, Any] = {
        "component_count": component_count,
        "vector_count": vector_count,
        "languages": languages,
    }
    statistics = space_statistics(ctx, prior_kb)
    if statistics is not None:
        extra["statistics"] = statistics
    extra.update(ctx._language_set_record_fields(swap_succeeded=result.success))
    if result.success:
        extra.update(applied_pattern_fields(ctx.prior_status))
        extra["call_graph_version"] = CALL_GRAPH_VERSION
    if ctx._clone_dir is not None:
        extra.update(ignore_status_fields(ctx._clone_dir, ctx.space_id, ctx.prior_status))

    ctx.codekb_service._update_pipeline_status(
        ctx.space_id,
        "REFRESHING",
        "commit_kb",
        "completed",
        extra=extra,
    )

    logger.info(
        "refresh.commit_kb.done",
        extra={
            "space_id": ctx.space_id,
            "component_count": component_count,
            "vector_count": vector_count,
            "language_set_recorded": ctx.LANGUAGE_SET_FIELD in extra,
        },
    )


def space_statistics(ctx: RefreshContext, kb: KnowledgeBase) -> dict[str, Any] | None:
    """The status statistics creation records, from the committed KB; None if unavailable."""
    try:
        # Without the heuristic analyzer, so the committed components aren't touched.
        statistics_context = ctx.codekb_service.orchestrator._initialize_context(
            kb, business_behavior_enabled=False
        )
        statistics = dict(statistics_context.statistics)
    except Exception as exc:
        # The KB is already committed; stale statistics must not fail the run.
        logger.warning(
            "refresh.commit_kb.statistics_failed",
            extra={"space_id": ctx.space_id, "error": str(exc)},
        )
        return None
    prior_statistics = dict(ctx.prior_status.get("statistics") or {})
    # Absent means none, so an earlier run's counts must not show through.
    prior_statistics.pop("member_references", None)
    prior_statistics.pop("member_reference_problem_count", None)
    return {**prior_statistics, **statistics}


def language_set_record_fields(ctx: RefreshContext, *, swap_succeeded: bool) -> dict[str, Any]:
    """The record fields to write at this commit, which may be none.

    Written only where the KB swap itself succeeded, so a failed swap leaves the
    upgrade outstanding. A smaller set is never written.
    """
    if not swap_succeeded:
        logger.warning(
            "refresh.language_set.not_recorded",
            extra={"space_id": ctx.space_id, "reason": "kb_swap_failed"},
        )
        return {}

    if ctx._language_set_case in ("smaller", "mixed"):
        logger.info(
            "refresh.language_set.not_recorded",
            extra={
                "space_id": ctx.space_id,
                "reason": f"current_set_{ctx._language_set_case}",
                "recorded_languages": ctx._recorded_language_set,
                "current_languages": ctx._current_language_set,
            },
        )
        return {}

    from datetime import datetime, timezone

    return {
        ctx.LANGUAGE_SET_FIELD: ctx._current_language_set,
        ctx.LANGUAGE_SET_RECORDED_AT_FIELD: datetime.now(timezone.utc).isoformat(),
    }
