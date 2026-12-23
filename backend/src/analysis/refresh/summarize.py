"""Refresh phase 6: re-describe the changed components and write their vectors."""

from __future__ import annotations

import asyncio
import dataclasses
from functools import partial
from typing import TYPE_CHECKING, Any

from ...core.logging_utils import get_logger
from ...core.models import KnowledgeBase, RefreshPlan
from ...core.token_usage import operation_usage, workload_record
from ...vector.document_summarizer import summarize_documents
from ...vector.summarizer_stop import STOPPED_REASON, end_summary_on_stop
from ..errors import RefreshFailed, RunStopped
from .batch_record import BatchRecorder, restore_summarized
from .merge import rebase_merged_paths
from .phase_state import usage_before_run

if TYPE_CHECKING:
    from .context import RefreshContext

logger = get_logger(__name__)


def step_summarize_changed(ctx: RefreshContext) -> None:
    """Re-summarize changed components and stale callers.

    AI descriptions stay in the vector index only: callee context is read
    from it, and nothing is written to the KB. Skipped when space creation
    ran no summarization.

    Raises:
        RefreshFailed: If summarization fails critically.
    """
    plan = ctx._refresh_plan
    prior_kb = ctx._prior_kb
    assert plan is not None, "merge step must produce a RefreshPlan"
    assert prior_kb is not None, "merge step must load prior KB"

    if not creation_summarized(ctx):
        logger.info(
            "refresh.summarize_changed.skipped",
            extra={
                "space_id": ctx.space_id,
                "reason": "no_prior_summaries",
            },
        )
        ctx._summarization_skipped = True
        ctx.codekb_service._update_pipeline_status(
            ctx.space_id,
            "REFRESHING",
            "summarize_changed",
            "skipped",
            extra={"reason": "prior analysis did not include summarization"},
        )
        return

    # If the plan is empty (identical SHA), skip summarization
    if plan.is_empty():
        ctx.codekb_service._update_pipeline_status(
            ctx.space_id,
            "REFRESHING",
            "summarize_changed",
            "completed",
            extra={
                "summarize_total": 0,
                "summarize_done": 0,
                "summarize_percent": 0.0,
            },
        )
        return

    continued_plan = resumed_plan(ctx)
    plan = continued_plan if continued_plan is not None else ctx._add_undescribed_promoted(plan)
    target_ids = plan.components_to_summarize()
    if not target_ids:
        ctx.codekb_service._update_pipeline_status(
            ctx.space_id,
            "REFRESHING",
            "summarize_changed",
            "completed",
            extra={
                "summarize_total": 0,
                "summarize_done": 0,
                "summarize_percent": 0.0,
            },
        )
        return

    if ctx._checkpoint_writer is not None:
        ctx._checkpoint_writer.store_outputs("summarize_changed", {"refresh_plan": plan.to_dict()})
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id,
        "REFRESHING",
        "summarize_changed",
        "in_progress",
        extra={
            "summarize_total": len(target_ids),
            "summarize_done": 0,
            "summarize_percent": 0.0,
        },
    )

    # Unchanged callees then render as CACHED DESCRIPTION, so they aren't re-described.
    try:
        prior_descriptions = load_callee_descriptions(ctx, prior_kb, target_ids)
    except Exception as exc:
        logger.error(
            "refresh.summarize_changed.prior_descriptions_failed",
            extra={"space_id": ctx.space_id, "error": str(exc)},
        )
        # Prompting with raw callee source instead would re-describe every callee.
        raise RefreshFailed(
            step="summarize_changed",
            reason="prior_descriptions_unavailable",
            detail=f"Could not read existing descriptions from the vector index: {exc}",
        )

    # Construct the summarizer
    import time as _time

    from ...vector.topdown_summarizer import TopDownSummarizer

    clone_dir = ctx._clone_dir
    assert clone_dir is not None

    # Throttle S3 progress writes: at most once every 15 seconds
    _last_progress_write = [0.0]

    def _on_progress(done: int, total: int) -> None:
        if recorder is not None:
            recorder.flush(summarizer.token_usage)
        now = _time.monotonic()
        if done > 0 and done < total and (now - _last_progress_write[0]) < 15.0:
            return
        _last_progress_write[0] = now
        pct = round((done / total) * 100, 1) if total > 0 else 0.0
        ctx.codekb_service._update_pipeline_status(
            ctx.space_id,
            "REFRESHING",
            "summarize_changed",
            "in_progress",
            extra={
                **_running_usage(ctx, summarizer),
                "summarize_total": total,
                "summarize_done": done,
                "summarize_percent": pct,
            },
        )

    writer = ctx._checkpoint_writer
    recorder = (
        BatchRecorder(
            ctx.codekb_service,
            writer,
            ctx.space_id,
            next_batch_seq=ctx._resume.next_batch_seq if ctx._resume is not None else 0,
        )
        if writer is not None and writer.started
        else None
    )
    summarizer = TopDownSummarizer(
        str(clone_dir),
        ctx.space_id,
        codekb_service=recorder or ctx.codekb_service,
        on_progress=_on_progress,
        omit_low_business_relevance=ctx._business_behavior_enabled,
        language_directive=ctx.codekb_service._resolve_analysis_language(ctx.space_id),
        model_override=ctx.prior_status.get("model_id"),
    )
    end_summary_on_stop(summarizer, ctx._control)
    if ctx._resume is not None:
        restore_summarized(summarizer, ctx._resume)

    # Point the service context at the MERGED knowledge base (rebuilt call
    # graph + freshly parsed components) for the duration of summarization.
    # The summarizer resolves every lookup — get_components_by_depth,
    # get_max_depth, get_call_graph_with_source, index_component_description —
    # through codekb_service._load_context(). During a refresh the canonical KB has
    # NOT been swapped yet, so without this injection those lookups would run
    # against the pre-refresh KB: newly added components would be invisible
    # (never summarized or indexed) and the prior call graph would be used
    # instead of the rebuilt one.
    ctx._inject_merged_context()
    try:
        summary_stats = asyncio.run(
            summarizer.summarize_all(
                targets=set(target_ids), prior_descriptions=prior_descriptions
            )
        )
        summarize_documents(
            summarizer,
            ctx._merged_components,
            clone_dir,
            partial(ctx.codekb_service.index_component_description, ctx.space_id),
            summary_stats,
            targets=set(target_ids),
        )
    except Exception as exc:
        logger.error(
            "refresh.summarize_changed.failed",
            extra={
                "space_id": ctx.space_id,
                "target_count": len(target_ids),
                "error": str(exc),
            },
        )
        raise RefreshFailed(
            step="summarize_changed",
            reason="summarization_failed",
            detail=f"Targeted summarization failed: {exc}",
        )
    finally:
        if recorder is not None:
            recorder.flush(summarizer.token_usage)
        # Restore repo-relative file paths and drop the merged
        # context so readers see the still-canonical prior KB until commit_kb.
        rebase_merged_paths(ctx, to_absolute=False)
        ctx.codekb_service.invalidate_context(ctx.space_id)
        # Recorded on every exit, so a failed run's tokens are still counted.
        ctx._refresh_token_usage = operation_usage(
            [
                {
                    "token_usage": summarizer.token_usage.to_dict(),
                    "llm_workload": workload_record(
                        summarizer._llm, summarizer.token_usage, summarizer._bedrock_region
                    ),
                }
            ]
        )
        ctx._refresh_region = summarizer._bedrock_region
        ctx._summarized_descriptions = {
            cid: summarizer._description_cache[cid]
            for cid in summarizer._indexed_cache
            if summarizer._description_cache.get(cid)
        }
        ctx._vectors_upserted = len(ctx._summarized_descriptions)

    # Stopped early: some targets still have their prior descriptions. Fail the
    # refresh before the KB is written, so the next one repeats the same diff.
    stop_reason = summary_stats.get("stopped_early")
    if stop_reason == STOPPED_REASON:
        raise RunStopped("summarize_changed")
    if stop_reason:
        raise RefreshFailed(
            step="summarize_changed",
            reason="stopped_early",
            detail=stopped_early_remedy(stop_reason),
        )

    # Matches the total the summarizer's progress reported.
    summarized = len(target_ids) - summary_stats.get("skipped_low_business_relevance", 0)
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id,
        "REFRESHING",
        "summarize_changed",
        "completed",
        extra={
            "summarize_total": summarized,
            "summarize_done": summarized,
            "summarize_percent": 100.0,
            "total_analyzed": summary_stats.get("total_analyzed", 0),
            "summarize_coverage": summary_stats.get("coverage"),
        },
    )

    logger.info(
        "refresh.summarize_changed.done",
        extra={
            "space_id": ctx.space_id,
            "target_count": len(target_ids),
            "total_analyzed": summary_stats.get("total_analyzed", 0),
            "descriptions_indexed": len(ctx._summarized_descriptions),
        },
    )


def resumed_plan(ctx: RefreshContext) -> RefreshPlan | None:
    """The plan an interrupted run summarized under, when this run continues it."""
    if ctx._resume is None or "summarize_changed" not in ctx._resume.outputs:
        return None
    plan = RefreshPlan.from_dict(ctx._resume.outputs["summarize_changed"]["refresh_plan"])
    ctx._refresh_plan = plan
    return plan


def creation_summarized(ctx: RefreshContext) -> bool:
    """True if space creation ran AI summarization. The KB can't say: it holds no AI text."""
    steps = ctx.prior_status.get("pipeline_steps") or []
    if any(s.get("step") == "summarize" and s.get("status") == "completed" for s in steps):
        return True
    # Older refresh code replaced pipeline_steps with its own steps, dropping "summarize".
    return int(ctx.prior_status.get("vector_count") or 0) > 0


def load_callee_descriptions(
    ctx: RefreshContext, kb: KnowledgeBase, target_ids: frozenset[str]
) -> dict[str, str]:
    """Stored descriptions of the unchanged callees that appear in the targets' prompts."""
    # A cached target would have its own SOURCE masked, and the LLM would skip it.
    callees = (
        ctx._reachable_within(kb.call_graph, target_ids, ctx._prompt_hops()) - target_ids
    )
    if not callees:
        return {}
    descriptions = ctx.vectors_client.get_descriptions(sorted(callees))
    logger.info(
        "refresh.summarize_changed.prior_descriptions",
        extra={
            "space_id": ctx.space_id,
            "callees": len(callees),
            "with_description": len(descriptions),
        },
    )
    return descriptions


def vector_count(ctx: RefreshContext) -> int:
    """Prior count, plus new descriptions, minus removed and demoted ones whose delete worked."""
    plan = ctx._refresh_plan
    assert plan is not None
    # Re-describing an existing function overwrites its vector, so only new IDs add one.
    prior_ids = (
        plan.preserved_component_ids | plan.evicted_component_ids
    ) - plan.undescribed_component_ids
    added = len(set(ctx._summarized_descriptions) - prior_ids)
    deleted = ctx._removed_callables | ctx._demoted_with_vectors
    removed = len(deleted - set(ctx._vector_errors))
    return max(0, int(ctx.prior_status.get("vector_count") or 0) + added - removed)


def _running_usage(ctx: RefreshContext, summarizer: Any) -> dict[str, Any]:
    """The usage fields to write with a progress report, so a killed run keeps its record."""
    if summarizer.token_usage.is_empty():
        return {}
    status = ctx.codekb_service._read_status(ctx.space_id) or {}
    token_usage = status.get("token_usage") or {}
    token_usage["space_refresh"] = ctx.codekb_service._record_recurring_usage(
        usage_before_run(ctx),
        operation_usage(
            [
                {
                    "token_usage": summarizer.token_usage.to_dict(),
                    "llm_workload": workload_record(
                        summarizer._llm, summarizer.token_usage, summarizer._bedrock_region
                    ),
                }
            ]
        ),
        trigger=(ctx._new_commit_hash or "")[:7] or "refresh",
        extra={"git_commit_hash": ctx._new_commit_hash},
    )
    return {"token_usage": token_usage}


def stopped_early_remedy(stop_reason: str) -> str:
    """User-facing cause and fix; the budget figures stay in the summarizer's log."""
    if stop_reason == "token_budget_reached":
        # A retry repeats the same diff, so it stops at the same point until the budget rises.
        return (
            "AI summarization reached its token budget before finishing. Ask an "
            "administrator to raise the token budget, then use Refresh space."
        )
    if stop_reason == "circuit_breaker_open":
        return (
            "AI summarization stopped after repeated Bedrock failures. "
            "Use Refresh space to try again."
        )
    if stop_reason == "incomplete_coverage":
        return (
            "AI summarization finished but some functions still have no "
            "description (the model did not return them). Use Refresh space "
            "to try again; see the service logs for the affected functions."
        )
    return "AI summarization stopped early. Use Refresh space to try again."


def prompt_hops() -> int:
    """Call levels a summarization prompt shows below its function."""
    from ...core.config import require_config

    # call_graph_depth counts the function itself as the first level.
    return int(require_config("analysis.call_graph_depth")) - 1


def score_business_relevance(ctx: RefreshContext) -> None:
    """Re-score every callable over the rebuilt call graph, as creation does."""
    # A graph rebuild describes nothing, so a function it promoted would stay undescribed.
    if not ctx._business_behavior_enabled or ctx._graph_rebuild_only:
        return
    prior_kb = ctx._prior_kb
    assert prior_kb is not None, "merge step must load prior KB"
    from ..business_relevance_analyzer import BusinessRelevanceAnalyzer

    # Path tokens count toward the score, so score the paths creation scored.
    root = ctx._analysis_work_dir()
    components = prior_kb.components
    relative = [c.file_path for c in components]
    for component in components:
        component.file_path = root / component.file_path
    metadata = prior_kb.analysis_metadata if isinstance(prior_kb.analysis_metadata, dict) else {}
    try:
        BusinessRelevanceAnalyzer(metadata.get("business_context")).score_components(
            components, prior_kb.call_graph
        )
    finally:
        for component, path in zip(components, relative):
            component.file_path = path
    tiers = {c.id: c.business_behavior.business_relevance_tier for c in components}
    prior_low = {cid for cid, tier in ctx._prior_tiers.items() if tier == "low"}
    now_low = {cid for cid, tier in tiers.items() if tier == "low"}
    # Creation skipped these as low; now a fresh index would describe them.
    ctx._promoted_ids = frozenset((prior_low - now_low) & ctx._stale_candidates)
    # A fresh index would not describe these; their prior vectors are deleted.
    ctx._demoted_ids = frozenset((now_low & set(ctx._prior_tiers)) - prior_low)


def add_undescribed_promoted(ctx: RefreshContext, plan: RefreshPlan) -> RefreshPlan:
    """Add promoted components that have no description yet to the plan."""
    if not ctx._promoted_ids:
        return plan
    try:
        described = ctx.vectors_client.get_descriptions(sorted(ctx._promoted_ids))
    except Exception as exc:
        # Fatal, unlike the demoted lookup: the new tiers are persisted, so a skipped
        # promotion is never retried and the function stays undescribed for good.
        raise RefreshFailed(
            step="summarize_changed",
            reason="prior_descriptions_unavailable",
            detail=f"Could not read existing descriptions from the vector index: {exc}",
        )
    undescribed = ctx._promoted_ids - set(described)
    if not undescribed:
        return plan
    plan = dataclasses.replace(plan, undescribed_component_ids=frozenset(undescribed))
    ctx._refresh_plan = plan
    logger.info(
        "refresh.summarize_changed.promoted",
        extra={"space_id": ctx.space_id, "undescribed_promoted": len(undescribed)},
    )
    return plan
