"""The state each refresh phase leaves for the phases after it, as JSON for a resume checkpoint.

Only phases whose result cannot be recomputed locally are persisted. The clone, the prior-commit
fetch, the diff and the language-set comparison are deterministic at the recorded commit and are
simply run again.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ...core.token_usage import operation_usage
from ...core.models import Component, FileChange, ParseFailureReport, RefreshPlan
from ...flow.member_references import COUNTS_KEY, RECORDS_KEY, MemberReference
from ..errors import RefreshFailed
from ..run_checkpoint import RefreshCheckpoint, ResumeState, code_fingerprint

if TYPE_CHECKING:
    from .context import RefreshContext

logger = logging.getLogger(__name__)


def _capture_parse_changed(ctx: RefreshContext) -> dict[str, Any]:
    return {
        "parsed_components": [component.to_dict() for component in ctx._parsed_components],
        "parse_failure_reports": [report.to_dict() for report in ctx._parse_failure_reports],
        "parsed_member_references": [asdict(item) for item in ctx._parsed_member_references],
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
        "member_reference_metadata": {
            key: value
            for key, value in ctx._prior_kb.analysis_metadata.items()
            if key in (RECORDS_KEY, COUNTS_KEY)
        },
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


def _capture_stage_kb(ctx: RefreshContext) -> dict[str, Any]:
    assert ctx._prior_kb is not None
    return {"analysis_metadata": ctx._prior_kb.analysis_metadata}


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
    "stage_kb": _capture_stage_kb,
    "vector_deletes": _capture_vector_deletes,
    "commit_kb": _capture_commit_kb,
}


def _restore_parse_changed(ctx: RefreshContext, outputs: dict[str, Any]) -> None:
    clone_dir = ctx._clone_dir
    assert clone_dir is not None, "clone step must run before parse_changed is restored"
    # The Dart qualifier reads the clone, so it is built again. It also widens the changed set,
    # which the stored one below replaces.
    ctx._prepare_dart_library_qualification(clone_dir)
    ctx._parsed_components = [Component.from_dict(item) for item in outputs["parsed_components"]]
    ctx._parse_failure_reports = [
        ParseFailureReport.from_dict(item) for item in outputs["parse_failure_reports"]
    ]
    # A checkpoint written by an earlier build has no member references.
    ctx._parsed_member_references = [
        MemberReference(**item) for item in outputs.get("parsed_member_references", [])
    ]
    ctx._parse_dropped_paths = frozenset(outputs["parse_dropped_paths"])
    ctx._injected_added_paths = frozenset(outputs["injected_added_paths"])
    ctx._injected_part_paths = frozenset(outputs["injected_part_paths"])
    ctx._file_changes = [FileChange.from_dict(item) for item in outputs["file_changes"]]
    ctx._generated_files_excluded = outputs["generated_files_excluded"]
    ctx._generated_file_paths_excluded = set(outputs["generated_file_paths_excluded"])


def _restore_merge(ctx: RefreshContext, outputs: dict[str, Any]) -> None:
    prior_kb = ctx._ensure_prior_kb()
    if prior_kb is None:
        raise RefreshFailed(
            step="merge",
            reason="kb_load_failed",
            detail="Failed to load the prior knowledge base to resume the refresh.",
        )
    ctx._prior_kb = prior_kb
    ctx._refresh_plan = RefreshPlan.from_dict(outputs["refresh_plan"])
    ctx._stale_candidates = frozenset(outputs["stale_candidates"])
    ctx._removed_callables = frozenset(outputs["removed_callables"])
    ctx._prior_tiers = outputs["prior_tiers"]
    ctx._parsed_components = [Component.from_dict(item) for item in outputs["parsed_components"]]


def _restore_rebuild_call_graph(ctx: RefreshContext, outputs: dict[str, Any]) -> None:
    assert ctx._prior_kb is not None, "merge must be restored before rebuild_call_graph"
    ctx._merged_components = [Component.from_dict(item) for item in outputs["merged_components"]]
    ctx._prior_kb.components = ctx._merged_components
    ctx._prior_kb.call_graph = outputs["call_graph"]
    stored_metadata = outputs.get("member_reference_metadata", {})
    for key in (RECORDS_KEY, COUNTS_KEY):
        ctx._prior_kb.analysis_metadata.pop(key, None)
    ctx._prior_kb.analysis_metadata.update(stored_metadata)
    ctx._refresh_plan = RefreshPlan.from_dict(outputs["refresh_plan"])
    ctx._promoted_ids = frozenset(outputs["promoted_ids"])
    ctx._demoted_ids = frozenset(outputs["demoted_ids"])


def _restore_summarize_changed(ctx: RefreshContext, outputs: dict[str, Any]) -> None:
    ctx._refresh_plan = RefreshPlan.from_dict(outputs["refresh_plan"])
    ctx._summarization_skipped = outputs["summarization_skipped"]
    ctx._refresh_token_usage = outputs["token_usage"]
    ctx._refresh_region = outputs["region"]
    ctx._summarized_descriptions = outputs["summarized_descriptions"]
    ctx._vectors_upserted = len(ctx._summarized_descriptions)


def _restore_stage_kb(ctx: RefreshContext, outputs: dict[str, Any]) -> None:
    assert ctx._prior_kb is not None, "merge must be restored before stage_kb"
    ctx._prior_kb.analysis_metadata = outputs["analysis_metadata"]


def _restore_vector_deletes(ctx: RefreshContext, outputs: dict[str, Any]) -> None:
    ctx._demoted_with_vectors = frozenset(outputs["demoted_with_vectors"])
    ctx._vectors_deleted = outputs["vectors_deleted"]
    ctx._vector_errors = outputs["vector_errors"]
    ctx._refresh_errors = outputs["refresh_errors"]


def _restore_commit_kb(ctx: RefreshContext, outputs: dict[str, Any]) -> None:
    ctx._kb_committed = True
    ctx._caches_dropped = outputs["caches_dropped"]


_RESTORES: dict[str, Callable[[RefreshContext, dict[str, Any]], None]] = {
    "parse_changed": _restore_parse_changed,
    "merge": _restore_merge,
    "rebuild_call_graph": _restore_rebuild_call_graph,
    "summarize_changed": _restore_summarize_changed,
    "stage_kb": _restore_stage_kb,
    "vector_deletes": _restore_vector_deletes,
    "commit_kb": _restore_commit_kb,
}


# Completed phases that a resumed run never repeats: they change the space, call a model, or are
# restored for the phases after them. Absent: the clone, the prior-commit fetch, the diff and the
# language-set comparison, which are deterministic at the recorded commit and are run again.
RESTORED_PHASES = frozenset(
    {*_RESTORES, "invalidate_caches", "mark_overviews_stale"}
)


def restore(phase: str, ctx: RefreshContext, outputs: dict[str, Any]) -> None:
    """Set the context to what the phase had left, from the outputs a first run stored."""
    restore_phase = _RESTORES.get(phase)
    if restore_phase is not None:
        restore_phase(ctx, outputs)


def capture(phase: str, ctx: RefreshContext) -> dict[str, Any] | None:
    """The outputs of a just completed phase, or None for a phase that has none to keep."""
    capture_phase = _CAPTURES.get(phase)
    return capture_phase(ctx) if capture_phase is not None else None


def restore_if_completed(phase: str, ctx: RefreshContext) -> bool:
    """Restore the phase from the interrupted run's outputs; False when it has to run."""
    resume = ctx._resume
    if resume is None or phase not in resume.checkpoint.completed_phases:
        return False
    if phase not in RESTORED_PHASES:
        return False
    restore(phase, ctx, resume.outputs.get(phase, {}))
    return True


def usage_before_run(ctx: RefreshContext) -> dict[str, Any]:
    """The space_refresh token record as it was before this run, which the run adds itself to.

    A resumed run's status already holds part of its own usage; its checkpoint does not.
    """
    earlier = ctx._resume.checkpoint.prior_usage if ctx._resume is not None else None
    if earlier is not None:
        return earlier
    return (ctx.prior_status.get("token_usage") or {}).get("space_refresh") or {}


def record_interrupted_usage(codekb_service: Any, space_id: str, resume: ResumeState) -> None:
    """Record what an interrupted refresh had spent, before deciding what becomes of it.

    Its batch records are written more often than its status, so they may hold more.
    """
    status = codekb_service._read_status(space_id)
    if status is None or resume.usage.is_empty():
        return
    token_usage = status.get("token_usage") or {}
    record = token_usage.get("space_refresh") or {}
    before = resume.checkpoint.prior_usage
    # The status record already holds part of this run when it is ahead of the one before it.
    started = before is not None and record.get("generation_count", 0) > before.get(
        "generation_count", 0
    )
    latest = record["recent"][-1] if started else {}
    spent = resume.usage.totals()
    if latest.get("totals", {}).get("total", 0) >= spent["total"]:
        return
    part: dict[str, Any] = {"token_usage": resume.usage.to_dict()}
    if workloads := latest.get("workloads"):
        part["llm_workload"] = {**workloads[0], **spent}
    token_usage["space_refresh"] = codekb_service._record_recurring_usage(
        record if before is None else before,
        operation_usage([part]),
        trigger=resume.checkpoint.new_commit[:7] or "refresh",
        extra={"git_commit_hash": resume.checkpoint.new_commit},
    )
    codekb_service._write_status(space_id, {**status, "token_usage": token_usage})


def begin_resumed_run(ctx: RefreshContext) -> None:
    """Continue the interrupted run's checkpoint and flag the lock this run was handed."""
    resume = ctx._resume
    if resume is None:
        return
    # Spent by the interrupted run; a stop may end this one before summarization counts it.
    ctx._refresh_token_usage = operation_usage([{"token_usage": resume.usage.to_dict()}])
    logger.info(
        "refresh.resume",
        extra={
            "space_id": ctx.space_id,
            "run_id": resume.checkpoint.run_id,
            "completed_phases": resume.checkpoint.completed_phases,
        },
    )
    if ctx._checkpoint_writer is not None:
        ctx._checkpoint_writer.adopt(resume.checkpoint)
        if ctx._control is not None:
            ctx._control.mark_checkpoint()


def record_completed(phase: str, ctx: RefreshContext) -> None:
    """Name the phase in the checkpoint with its outputs; the clone starts the checkpoint."""
    writer = ctx._checkpoint_writer
    if writer is None:
        return
    if phase == "clone" and not writer.started:
        writer.start(_new_checkpoint(ctx, writer.run_id))
        if writer.started and ctx._control is not None:
            ctx._control.mark_checkpoint()
    if writer.started:
        writer.phase_completed(phase, capture(phase, ctx))


def _new_checkpoint(ctx: RefreshContext, run_id: str) -> RefreshCheckpoint:
    now = datetime.now(timezone.utc).isoformat()
    return RefreshCheckpoint(
        run_id=run_id,
        code_fingerprint=code_fingerprint(),
        prior_commit=ctx._prior_commit_hash or "",
        new_commit=ctx._new_commit_hash or "",
        branch=ctx.prior_status.get("branch") or None,
        refresh_actor_sub=ctx._refresh_actor_sub,
        prior_state=ctx.prior_status.get("status") or "READY",
        prior_vector_count=ctx.prior_status.get("vector_count"),
        prior_usage=usage_before_run(ctx),
        started_at=now,
        updated_at=now,
    )
