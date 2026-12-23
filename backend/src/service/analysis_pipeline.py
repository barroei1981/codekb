"""Analysis pipeline: the background worker that acquires, analyzes, summarizes and finalizes a new space."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from ..analysis.errors import LockLost, RunStopped
from ..analysis.orchestrator import AnalysisContext
from ..analysis.run_checkpoint import AnalysisResumeState
from ..core.config import require_config
from ..core.file_utils import discard_directory
from ..core.logging_utils import get_logger
from ..core.token_usage import operation_usage, workload_record
from ..vector.summarizer_stop import STOPPED_REASON, end_summary_on_stop
from .analysis_resume import (
    AnalysisCheckpointRecorder,
    RecordingIndexer,
    count_earlier_batches,
    recorder_for_run,
    record_acquire,
    restore_earlier_summaries,
)
from .errors import ServiceError

if TYPE_CHECKING:
    from .codekb_service import CodeKBService
    from .space_lock import RunControl

logger = get_logger(__name__)

STOPPED_ANALYSIS_ERROR = "Analysis stopped by user."
# The order the stages of a first analysis are listed in its token record.
USAGE_STAGES = ("summarization", "business_context", "earlier")


def _summarizer_part(summarizer: Any) -> dict[str, Any]:
    """The summarizer's tokens and settings so far, as a part for ``operation_usage``."""
    return {
        "token_usage": summarizer.token_usage.to_dict(),
        "llm_workload": workload_record(
            summarizer._llm, summarizer.token_usage, summarizer._bedrock_region
        ),
    }


def _checkpoint(control: "RunControl | None", safe_point: str) -> None:
    """Raise RunStopped when a stop was requested; the work after this point has not started."""
    if control is not None:
        control.checkpoint(safe_point)


class AnalysisPipeline:
    """Runs the pipeline of a new space; the orchestrator and source provider stay owned by the facade."""

    def __init__(self, facade: "CodeKBService") -> None:
        self._facade = facade

    def _run_pipeline(
        self,
        space_id: str,
        source_dir: Path,
        summarize: bool,
        omit_low_business_relevance: bool,
        acquire_source: Callable[[], dict[str, Any] | None],
        control: "RunControl | None" = None,
        resume: AnalysisResumeState | None = None,
    ) -> None:
        """Background worker: acquire source, analyze, summarize, finalize.

        This is the single pipeline used by both git-clone and zip-upload flows.
        The only variation is the source acquisition step, passed as a callable
        that returns source-specific metadata (or None on failure).

        ``source_dir`` is the ``-analysis`` working tree, not the space's cache
        entry. Keeping the two apart is what makes eviction safe without a lease
        table: this tree is scratch by name, so nothing will reclaim it while the
        pipeline is running, and the ``finally`` below returns the disk when the
        pipeline ends however it ends.
        """
        # The cached source tree, if any, is about to be superseded by whatever this
        # run produces, so drop it now rather than let a reader serve the previous
        # revision. The refresh pipeline does the same in _step_invalidate_caches.
        # discard_directory does not raise, so a failed delete cannot escape ahead of
        # the error handler below and strand the space in ANALYZING with no terminal
        # status written.
        self._facade.source_provider.invalidate(space_id)

        # A working tree left by an earlier attempt (killed container, retried
        # submission) would otherwise be cloned into and confuse the analysis.
        discard_directory(source_dir)
        source_dir.mkdir(parents=True, exist_ok=True)

        # Ask for room before the clone or unzip: one of the two places the local
        # cache grows. make_room only enforces the size ceiling against existing cache
        # entries — the incoming source's size isn't knowable here — so it bounds
        # CodeKB's own cache, not total disk. Free space is not consulted. Never raises.
        self._facade.source_provider.make_room(incoming_space_id=space_id)

        recorder = recorder_for_run(
            self._facade, space_id, control, summarize, omit_low_business_relevance, resume
        )
        # The phases an interrupted run of this analysis completed; its outputs are reused.
        completed_phases = resume.checkpoint.completed_phases if resume is not None else []
        lease_lost = False
        # Tokens spent so far, by stage, for a run that a stop ends before it is finalized.
        spent_usage: dict[str, Any] = {}
        if resume is not None:
            spent_usage["summarization"] = {"token_usage": resume.usage.to_dict()}
        try:
            # Step 1: Acquire source (git clone or zip extract)
            source_metadata = acquire_source()
            if source_metadata is None:
                return  # acquisition failed and already wrote FAILED status
            if "acquire" not in completed_phases:
                record_acquire(recorder, self._facade, space_id, source_metadata)
            _checkpoint(control, "acquire_source")

            # Step 2: Parse & analyze
            if "analyze" in completed_phases:
                ctx = self._load_analyzed_context(space_id)
            else:
                ctx = self._analyze_source(
                    space_id,
                    source_dir,
                    omit_low_business_relevance,
                    control,
                    recorder,
                    spent_usage,
                    prior_business_context=(
                        (self._facade._read_status(space_id) or {}).get("business_context")
                        if "business_context" in completed_phases
                        else None
                    ),
                )

            # Step 3: Space Overview — skipped during pipeline; user triggers it
            # on-demand via POST /spaces/{id}/generate-overview.

            # Step 4: Summarize (optional)
            summary_stats = None
            if summarize:
                summary_stats = self._run_summarization(
                    space_id,
                    source_dir,
                    ctx,
                    omit_low_business_relevance=omit_low_business_relevance,
                    control=control,
                    recorder=recorder,
                    resume=resume,
                    spent_usage=spent_usage,
                )

            # The finished record: a failed summarization returns no stats to take it from.
            self._record_usage(space_id, spent_usage)

            # Step 5: Save & finalize
            _checkpoint(control, "finalize")
            self._facade._finalize_pipeline(
                space_id, ctx, summarize, summary_stats, source_metadata
            )

        except RunStopped as stopped:
            logger.info("[worker] Analysis stopped for %s at %s", space_id, stopped.safe_point)
            self.end_stopped(space_id, spent_usage)
        except Exception as e:
            lease_lost = isinstance(e, LockLost)
            logger.error(f"[worker] Pipeline failed for {space_id}: {e}", exc_info=True)
            self._end_failed(space_id, str(e), **self._usage_fields(space_id, spent_usage))
        finally:
            # A run that lost its lease leaves the checkpoint to the replica that took it over.
            if not lease_lost:
                recorder.discard()
            # Return the working tree on every exit path — success, a step writing
            # FAILED and returning early, or an exception. It has no readers outside
            # this pipeline: source reads go through the provider, which hydrates the
            # cache entry from S3 instead. Mirrors RefreshOrchestrator.run().
            #
            # Not conditional on success. A failed analysis leaves an unusable
            # half-populated tree, and keeping it would hold disk that a working
            # space could use.
            discard_directory(source_dir)

    def _analyze_source(
        self,
        space_id: str,
        source_dir: Path,
        omit_low_business_relevance: bool,
        control: "RunControl | None",
        recorder: AnalysisCheckpointRecorder,
        spent_usage: dict[str, Any],
        prior_business_context: dict[str, Any] | None,
    ) -> AnalysisContext:
        """Parse the acquired source, export the knowledge base and record the analyze status."""
        self._facade._update_pipeline_status(space_id, "ANALYZING", "analyze", "in_progress")
        self._facade.invalidate_context(space_id)
        logger.info(f"[worker] Analyzing {source_dir} as space '{space_id}'...")

        def _on_business_context_status(
            step_status: str, business_context: dict[str, Any] | None
        ) -> None:
            if step_status == "in_progress":
                self._facade._update_pipeline_status(space_id, "ANALYZING", "analyze", "completed")
            extra = {"business_context": business_context} if business_context else {}
            if step_status != "in_progress":
                extra.update(self._usage_fields(space_id, spent_usage))
            self._facade._update_pipeline_status(
                space_id,
                "ANALYZING",
                "business_context",
                step_status,
                extra=extra or None,
            )
            if step_status == "completed":
                recorder.business_context_completed()
            if step_status != "in_progress":
                _checkpoint(control, "business_context")

        ctx = self._facade.orchestrator.analyze_space(
            source_dir,
            space_id,
            business_behavior_enabled=omit_low_business_relevance,
            on_business_context_status=_on_business_context_status,
            persisted_source_root=self._facade.source_provider.cache_path(space_id),
            prior_business_context=prior_business_context,
            spent_usage=spent_usage,
        )
        _checkpoint(control, "analyze")
        component_count = ctx.knowledge_base.get_component_count()
        languages = sorted({c.language for c in ctx.knowledge_base.components})

        # No components means none of the files matched a supported
        # language parser (a repository written entirely in a language
        # CodeKB has no parser for). Fail with a clear, actionable message
        # rather than producing an empty space.
        if component_count == 0:
            supported = ", ".join(sorted(self._facade.orchestrator.get_supported_languages()))
            raise ServiceError(
                "No analyzable source code was found in this repository. "
                "CodeKB analyzed the cloned source but did not find any files "
                "written in a supported programming language, so there was "
                "nothing to index.\n\n"
                f"Supported languages: {supported}.\n\n"
                "If this repository is written in a language that isn't in "
                "that list, it can't be analyzed yet. Otherwise, double-check "
                "that you pointed CodeKB at the correct repository and branch, "
                "and check the exclusion patterns on the Settings page: files "
                "matching them are not analyzed."
            )

        self._facade._update_pipeline_status(
            space_id,
            "ANALYZING",
            "analyze",
            "completed",
            extra={
                "component_count": component_count,
                "languages": languages,
                "statistics": ctx.statistics,
                # Record the id scheme this space was indexed under so the
                # catalog can tell new (V2 path-hashed) spaces from legacy
                # (V1 stem) ones without importing the full KB.
                "id_scheme": getattr(ctx.knowledge_base, "id_scheme", ""),
            },
        )
        recorder.analyze_completed()
        logger.info(
            f"[worker] Analysis complete: {component_count} components, languages={languages}"
        )
        return ctx

    def _load_analyzed_context(self, space_id: str) -> AnalysisContext:
        """The context of an analysis whose knowledge base was exported, with its recorded statistics."""
        ctx = self._facade.orchestrator.load_space(space_id)
        ctx.statistics = (self._facade._read_status(space_id) or {})["statistics"]
        return ctx

    def end_stopped(self, space_id: str, spent_usage: dict[str, Any] | None = None) -> None:
        """Write the terminal status of an analysis a user stopped, with the tokens it spent."""
        self._end_failed(
            space_id,
            STOPPED_ANALYSIS_ERROR,
            stop_reason=STOPPED_REASON,
            failure_reason=STOPPED_REASON,
            **self._usage_fields(space_id, spent_usage or {}),
        )

    def _usage_fields(self, space_id: str, spent_usage: dict[str, Any]) -> dict[str, Any]:
        """The status fields that record the tokens a first analysis spent; empty for none."""
        creation_usage = operation_usage(
            spent_usage[stage] for stage in USAGE_STAGES if stage in spent_usage
        )
        if not creation_usage:
            return {}
        creation_usage["generated_at"] = datetime.now(timezone.utc).isoformat()
        existing = self._facade._read_status(space_id) or {}
        recorded = existing.get("token_usage") or {}
        return {
            "token_usage": {**recorded, "space_creation": creation_usage},
            # By stage, so that a run resumed after a kill keeps what it cannot repeat.
            "usage_stages": dict(spent_usage),
        }

    def _running_usage(
        self, space_id: str, summarizer: Any, spent_usage: dict[str, Any] | None
    ) -> dict[str, Any]:
        """The usage fields to write with a progress report, so a killed run keeps them."""
        if spent_usage is None or summarizer.token_usage.is_empty():
            return {}
        spent_usage["summarization"] = _summarizer_part(summarizer)
        return self._usage_fields(space_id, spent_usage)

    def _record_usage(self, space_id: str, spent_usage: dict[str, Any]) -> None:
        fields = self._usage_fields(space_id, spent_usage)
        if fields:
            status = self._facade._read_status(space_id) or {}
            self._facade._write_status(space_id, {**status, **fields})

    def _end_failed(self, space_id: str, error: str, **extra_fields: Any) -> None:
        """Write the terminal FAILED status, keeping what the space already recorded."""
        existing = self._facade._read_status(space_id) or {}
        # Keep existing fields so git_url + authz survive; a fresh dict would
        # drop git_url and make a failed private repo look like a public zip.
        failed_status: dict[str, Any] = {
            **{field: value for field, value in existing.items() if field != "resume_pending"},
            "space_id": space_id,
            "status": "FAILED",
            "error": error,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            **extra_fields,
        }
        self._facade._write_status(space_id, failed_status)

    def _run_summarization(
        self,
        space_id: str,
        source_dir: Path,
        ctx: AnalysisContext,
        omit_low_business_relevance: bool = False,
        control: "RunControl | None" = None,
        recorder: AnalysisCheckpointRecorder | None = None,
        resume: AnalysisResumeState | None = None,
        spent_usage: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Run the optional summarization step. Returns summary stats or None."""
        self._facade._update_pipeline_status(space_id, "SUMMARIZING", "summarize", "in_progress")
        logger.info(f"[worker] Starting summarization for '{space_id}'...")
        try:
            import asyncio
            import time as _time
            from ..vector.topdown_summarizer import TopDownSummarizer

            # Throttle S3 progress writes: at most once every 15 seconds
            _last_progress_write = [0.0]

            indexer = (
                RecordingIndexer(self._facade, recorder)
                if recorder and recorder.recording
                else None
            )

            def _on_progress(done: int, total: int) -> None:
                if indexer is not None:
                    indexer.flush(summarizer.token_usage)
                now = _time.monotonic()
                # Always write the first (0/N) and last (N/N), throttle the rest
                if done > 0 and done < total and (now - _last_progress_write[0]) < 15.0:
                    return
                _last_progress_write[0] = now
                pct = round((done / total) * 100, 1) if total > 0 else 0.0
                self._facade._update_pipeline_status(
                    space_id,
                    "SUMMARIZING",
                    "summarize",
                    "in_progress",
                    extra={
                        **self._running_usage(space_id, summarizer, spent_usage),
                        "summarize_total": total,
                        "summarize_done": done,
                        "summarize_percent": pct,
                    },
                )

            summarizer = TopDownSummarizer(
                str(source_dir),
                space_id,
                codekb_service=indexer or self._facade,
                on_progress=_on_progress,
                omit_low_business_relevance=omit_low_business_relevance,
                language_directive=self._facade._resolve_analysis_language(space_id),
            )
            end_summary_on_stop(summarizer, control)
            try:
                summary_stats = asyncio.run(
                    summarizer.summarize_all(
                        **restore_earlier_summaries(summarizer, space_id, resume)
                    )
                )
            finally:
                if spent_usage is not None:
                    spent_usage["summarization"] = _summarizer_part(summarizer)
            if resume is not None:
                count_earlier_batches(summary_stats, resume)
            stopped_early = summary_stats.get("stopped_early")
            if stopped_early == STOPPED_REASON:
                raise RunStopped("summarize")
            if stopped_early:
                # Stopped early: fail the step with a curated remedy under
                # summarize_remedy (kept separate from raw-str(e) summarize_error).
                if stopped_early == "invalid_llm_settings":
                    remedy = (
                        "AI summarization stopped because Bedrock rejected the "
                        "configured model settings. An administrator must correct "
                        "the CodeKB LLM settings named in the service logs, then "
                        "create a new space for this repository."
                    )
                else:
                    remedy = (
                        "AI summarization stopped early and did not cover "
                        "every component. To fix, create a new space for "
                        "this repository to re-run full summarization."
                    )
                self._facade._update_pipeline_status(
                    space_id,
                    "SUMMARIZING",
                    "summarize",
                    "failed",
                    extra={
                        "summarize_remedy": remedy,
                        "summarize_coverage": summary_stats.get("coverage"),
                    },
                )
                logger.warning(
                    f"[worker] Summarization stopped early for {space_id}: "
                    f"{stopped_early} ({summary_stats['total_analyzed']} analyzed)"
                )
            else:
                self._facade._update_pipeline_status(
                    space_id,
                    "SUMMARIZING",
                    "summarize",
                    "completed",
                    extra={
                        "vector_count": summary_stats["total_analyzed"],
                        "summarize_coverage": summary_stats.get("coverage"),
                    },
                )
                logger.info(
                    f"[worker] Summarization complete: "
                    f"{summary_stats['total_analyzed']} analyzed, "
                    f"{summary_stats['total_cached']} cached"
                )
            return summary_stats
        except RunStopped:
            raise
        except Exception as e:
            self._facade._update_pipeline_status(
                space_id,
                "SUMMARIZING",
                "summarize",
                "failed",
                extra={"summarize_error": str(e)},
            )
            logger.error(f"[worker] Summarization failed for {space_id}: {e}", exc_info=True)
            return None

    def _finalize_pipeline(
        self,
        space_id: str,
        ctx: AnalysisContext,
        summarize: bool,
        summary_stats: dict[str, Any] | None,
        source_metadata: dict[str, Any],
    ) -> None:
        """Write the final status after all pipeline steps complete."""
        saving_status = "SUMMARIZING" if summarize else "ANALYZING"
        self._facade._update_pipeline_status(space_id, saving_status, "save", "in_progress")
        kb = ctx.knowledge_base
        stats = ctx.statistics
        self._facade._update_pipeline_status(space_id, saving_status, "save", "completed")

        pipeline_steps = (self._facade._read_status(space_id) or {}).get("pipeline_steps", [])
        any_failed = any(s.get("status") == "failed" for s in pipeline_steps)
        final_status = "FAILED" if any_failed else "READY"
        failed_steps = [s.get("step") for s in pipeline_steps if s.get("status") == "failed"]

        component_count = ctx.knowledge_base.get_component_count()
        languages = sorted({c.language for c in ctx.knowledge_base.components})

        final_data: dict[str, Any] = {
            "space_id": space_id,
            "status": final_status,
            "component_count": component_count,
            "languages": languages,
            "source_directory": str(kb.source_directory),
            "version": kb.version,
            # Id scheme this space was indexed under (V2 for new spaces, empty
            # for legacy). Lets the catalog distinguish them without a full KB
            # import; refresh still reads the authoritative value off the KB.
            "id_scheme": getattr(kb, "id_scheme", ""),
            "created_at": kb.created_at,
            "statistics": stats,
            # The patterns this space was created with; refresh applies them for its life.
            "exclude_patterns": list(require_config("analysis.exclude_patterns")),
            **ctx.ignore_status,
            "vector_count": summary_stats["total_analyzed"] if summary_stats else 0,
            "pipeline_steps": pipeline_steps,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            **source_metadata,
        }
        # Preserve fields from intermediate status that aren't rebuilt here
        existing_status = self._facade._read_status(space_id) or {}
        if "space_name" not in final_data and existing_status.get("space_name"):
            final_data["space_name"] = existing_status["space_name"]
        if existing_status.get("created_by"):
            final_data["created_by"] = existing_status["created_by"]
        if existing_status.get("visibility"):
            final_data["visibility"] = existing_status["visibility"]
        # Preserve the authz fields written at create (the rebuild would drop them).
        for _authz_field in ("provider", "repo_key", "created_by_sub", "admitted_by"):
            if existing_status.get(_authz_field) is not None:
                final_data[_authz_field] = existing_status[_authz_field]
        if "omit_low_business_relevance" in existing_status:
            final_data["omit_low_business_relevance"] = existing_status[
                "omit_low_business_relevance"
            ]
        # Set at creation (overview_language can be changed by an Overview
        # regeneration); the rebuild above would otherwise drop them.
        for _lang_field in ("overview_language", "analysis_language"):
            if _lang_field in existing_status:
                final_data[_lang_field] = existing_status[_lang_field]
        if existing_status.get("space_overview_docs"):
            final_data["space_overview_docs"] = existing_status["space_overview_docs"]
        if existing_status.get("estimate"):
            final_data["estimate"] = existing_status["estimate"]
        business_context = existing_status.get("business_context") or (
            kb.analysis_metadata.get("business_context")
            if isinstance(kb.analysis_metadata, dict)
            else None
        )
        if business_context and business_context.get("error") != "disabled":
            final_data["business_context"] = business_context

        # Bedrock token consumption for this analysis run. Stored under a
        # per-operation token_usage map so later operations (overview, refresh)
        # add their own keys without clobbering this one.
        token_usage = existing_status.get("token_usage") or {}
        creation_usage = token_usage.get("space_creation") or self._facade._creation_usage(
            summary_stats, kb
        )
        if creation_usage:
            creation_usage["generated_at"] = datetime.now(timezone.utc).isoformat()
            token_usage["space_creation"] = creation_usage
        if token_usage:
            final_data["token_usage"] = token_usage

        # Space-level model identity (captured once; uniform across operations).
        final_data["bedrock_model"] = self._facade._model_metadata(
            summary_stats.get("region") if summary_stats else None
        )

        if any_failed:
            final_data["error"] = f"Pipeline step(s) failed: {', '.join(failed_steps)}"
            # Append only the curated remedy (never raw-str(e) summarize_error).
            if existing_status.get("summarize_remedy"):
                final_data["error"] += f" — {existing_status['summarize_remedy']}"

        self._facade._write_status(space_id, final_data)
        if final_status == "READY":
            self._facade.history.append(
                space_id,
                "analysis",
                uuid.uuid4().hex,
                kb,
                stats,
                source_metadata.get("git_commit_hash"),
            )

        # Drop any context cached *during* this run: the KB in S3 has just been
        # replaced, so a cached AnalysisContext built from the previous one is stale.
        self._facade.invalidate_context(space_id)
