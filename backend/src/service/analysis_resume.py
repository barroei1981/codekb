"""Progress records of a first analysis, so a replica can continue it after an interruption.

The source archive, the exported knowledge base and the stored descriptions are what the phases
leave behind; the checkpoint only names the phases that finished and the components already
described. A record that cannot be written is logged and never fails the run.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import tarfile
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError

from ..analysis import git_ops
from ..analysis.errors import GitCommandError
from ..analysis.run_checkpoint import (
    ANALYSIS_KIND,
    AnalysisCheckpoint,
    AnalysisResumeState,
    CheckpointLoader,
    CheckpointWriter,
    code_fingerprint,
)
from ..core.config import require_config
from ..core.file_utils import discard_directory
from ..core.token_usage import TokenUsage
from .creation_usage import record_interrupted_usage, set_recorded_usage_aside
from .errors import PipelineCapacityError
from .git_access import build_git_env
from .pipeline_pool import pipeline_pool
from .source_archive import extract_source_archive
from .space_lock_scope import run_locked

if TYPE_CHECKING:
    from .codekb_service import CodeKBService
    from .space_lock import LockLease, RunControl

logger = logging.getLogger(__name__)


class AnalysisCheckpointRecorder:
    """Writes the progress records of one first analysis from inside its pipeline.

    A recorder whose checkpoint was never started records nothing, so a run without a lease
    uses the same calls.
    """

    def __init__(
        self,
        writer: CheckpointWriter,
        next_batch_seq: int = 0,
        recorded_usage: TokenUsage | None = None,
    ) -> None:
        self._writer = writer
        self._lock = threading.Lock()
        self._next_batch_seq = next_batch_seq
        self._recorded_usage = TokenUsage().merge(recorded_usage)

    @property
    def recording(self) -> bool:
        return self._writer.started

    def started(self, checkpoint: AnalysisCheckpoint) -> None:
        self._writer.start(checkpoint)

    def acquire_completed(
        self, git_commit_hash: str | None, branch: str | None, source_archive_etag: str
    ) -> None:
        self._writer.phase_completed(
            "acquire",
            changes={
                "acquire": {
                    "git_commit_hash": git_commit_hash,
                    "branch": branch,
                    "source_archive_etag": source_archive_etag,
                }
            },
        )

    def business_context_completed(self) -> None:
        self._writer.phase_completed("business_context")

    def analyze_completed(self) -> None:
        """Called only after the knowledge base export returned."""
        self._writer.phase_completed("analyze")

    def flush_batch(self, component_ids: list[str], usage_total: TokenUsage) -> None:
        """Record the ids stored since the last record and the usage spent since it."""
        with self._lock:
            seq = self._next_batch_seq
            self._next_batch_seq += 1
            usage_delta = _usage_since(usage_total, self._recorded_usage)
            self._recorded_usage.merge(usage_delta)
        self._writer.component_batch_completed(seq, component_ids, usage_delta)

    def discard(self) -> None:
        self._writer.discard()


class RecordingIndexer:
    """Stands in for the service in a summarizer: it sees each description that is stored.

    Everything but ``index_component_description`` is the service's own. ``flush`` writes the
    ids stored since the last flush as one batch record.
    """

    def __init__(self, facade: "CodeKBService", recorder: AnalysisCheckpointRecorder) -> None:
        self._facade = facade
        self._recorder = recorder
        self._lock = threading.Lock()
        self._stored_since_flush: list[str] = []

    def index_component_description(
        self, space_id: str, component_id: str, description: str
    ) -> str:
        result = self._facade.index_component_description(space_id, component_id, description)
        if result.startswith("Stored"):
            with self._lock:
                self._stored_since_flush.append(component_id)
        return result

    def __getattr__(self, name: str) -> Any:
        return getattr(self._facade, name)

    def flush(self, usage_total: TokenUsage) -> None:
        with self._lock:
            stored, self._stored_since_flush = self._stored_since_flush, []
        if stored:
            self._recorder.flush_batch(stored, usage_total)


def recorder_for_run(
    facade: "CodeKBService",
    space_id: str,
    control: "RunControl | None",
    summarize: bool,
    omit_low_business_relevance: bool,
    resume: AnalysisResumeState | None = None,
) -> AnalysisCheckpointRecorder:
    """The recorder of a run: it starts or continues the checkpoint when the run has a lease."""
    store = facade.space_lock.store
    if control is None:
        return AnalysisCheckpointRecorder(CheckpointWriter(store, space_id, "", kind=ANALYSIS_KIND))
    if resume is not None:
        writer = CheckpointWriter(store, space_id, resume.checkpoint.run_id, kind=ANALYSIS_KIND)
        writer.adopt(resume.checkpoint)
        control.mark_checkpoint()
        return AnalysisCheckpointRecorder(writer, resume.next_batch_seq, resume.usage)
    status = facade._read_status(space_id) or {}
    source_kind = "git" if status.get("git_url") else "upload"
    now = datetime.now(timezone.utc).isoformat()
    writer = CheckpointWriter(store, space_id, control.lease.record.run_id, kind=ANALYSIS_KIND)
    recorder = AnalysisCheckpointRecorder(writer)
    recorder.started(
        AnalysisCheckpoint(
            run_id=writer.run_id,
            code_fingerprint=code_fingerprint(),
            source_kind=source_kind,
            branch_requested=status.get("branch") if source_kind == "git" else None,
            run_parameters={
                "summarize": summarize,
                "omit_low_business_relevance": omit_low_business_relevance,
                "analysis_language": status.get("analysis_language"),
            },
            actor_sub=status.get("created_by_sub") if source_kind == "git" else None,
            completed_phases=[],
            acquire=None,
            started_at=now,
            updated_at=now,
        )
    )
    if recorder.recording:
        control.mark_checkpoint()
    return recorder


def record_acquire(
    recorder: AnalysisCheckpointRecorder,
    facade: "CodeKBService",
    space_id: str,
    source_metadata: dict[str, Any],
) -> None:
    """Name the acquire phase in the checkpoint, with the ETag of the source archive it stored."""
    if not recorder.recording:
        return
    try:
        head = facade.kb_manager.s3_client.head_object(
            Bucket=facade.kb_manager._get_s3_bucket(), Key=facade._source_s3_key(space_id)
        )
    except Exception as error:
        logger.warning(
            "analysis.checkpoint.etag_unavailable",
            extra={"space_id": space_id, "error": str(error)},
        )
        return
    recorder.acquire_completed(
        source_metadata.get("git_commit_hash"), source_metadata.get("branch"), str(head["ETag"])
    )


def _usage_since(total: TokenUsage, earlier: TokenUsage) -> TokenUsage:
    """The tokens ``total`` holds beyond ``earlier``, model by model."""
    delta = TokenUsage()
    for model_id, tokens in dict(total.by_model).items():
        before = earlier.by_model.get(model_id)
        delta.add(
            model_id,
            input=tokens.input - (before.input if before else 0),
            output=tokens.output - (before.output if before else 0),
            thinking=tokens.thinking - (before.thinking if before else 0),
        )
    return delta


def restore_earlier_summaries(
    summarizer: Any, space_id: str, resume: AnalysisResumeState | None
) -> dict[str, Any]:
    """Count the earlier run's descriptions as done and its tokens as spent.

    Returns the arguments for ``summarize_all``: the stored descriptions, so callers see their
    callees' descriptions as in an uninterrupted run. The summarizer skips the components it
    counts as done, and reports its progress over all of them.
    """
    if resume is None:
        return {}
    from ..vector.s3_vectors_client import S3VectorsClient

    summarizer._indexed_cache.update(resume.summarized_ids)
    summarizer.token_usage.merge(resume.usage)
    return {"prior_descriptions": S3VectorsClient().get_descriptions(sorted(resume.summarized_ids))}


def count_earlier_batches(summary_stats: dict[str, Any], resume: AnalysisResumeState) -> None:
    """Add the components the earlier run described, as an uninterrupted run reports them."""
    summary_stats["total_analyzed"] += len(resume.summarized_ids)


RESUME_SOURCE_UNAVAILABLE = "resume_source_unavailable"
SOURCE_UNAVAILABLE_ERROR = "The analysed source is no longer available. Start the analysis again."
_ARCHIVE_SCRATCH_SUFFIX = "-resume-source.tar.gz"
_GIT_INIT_TIMEOUT_SECONDS = 30


def _unusable_archive_reason(error: ClientError) -> str:
    code = error.response.get("Error", {}).get("Code", "")
    return "etag_mismatch" if code in ("PreconditionFailed", "412") else "archive_missing"


def restore_source(
    kb_manager: Any, space_id: str, destination: Path, expected_etag: str
) -> str | None:
    """Extract the space's source archive into ``destination`` if it is still the recorded one.

    Returns None on success, otherwise why not: archive_missing, etag_mismatch or archive_unreadable.
    """
    archive_path = destination.parent / f"{space_id}{_ARCHIVE_SCRATCH_SUFFIX}"
    try:
        response = kb_manager.s3_client.get_object(
            Bucket=kb_manager._get_s3_bucket(),
            Key=f"spaces/{space_id}/source.tar.gz",
            IfMatch=expected_etag,
        )
        with open(archive_path, "wb") as archive_file:
            shutil.copyfileobj(response["Body"], archive_file)
        extract_source_archive(archive_path, destination)
    except ClientError as error:
        return _unusable_archive_reason(error)
    except (OSError, EOFError, ValueError, tarfile.TarError) as error:
        logger.warning(
            "analysis.resume.archive_unreadable", extra={"space_id": space_id, "error": str(error)}
        )
        discard_directory(destination)
        destination.mkdir(parents=True, exist_ok=True)
        return "archive_unreadable"
    finally:
        archive_path.unlink(missing_ok=True)
    return None


def _stored_archive_is_recorded(kb_manager: Any, space_id: str, expected_etag: str) -> str | None:
    """None while the stored source archive still has the recorded ETag, otherwise why not."""
    try:
        kb_manager.s3_client.head_object(
            Bucket=kb_manager._get_s3_bucket(),
            Key=f"spaces/{space_id}/source.tar.gz",
            IfMatch=expected_etag,
        )
    except ClientError as error:
        return _unusable_archive_reason(error)
    return None


def _fetch_recorded_commit(
    git_url: str, commit: str | None, actor_sub: str | None, destination: Path
) -> bool:
    """Rebuild the source from the recorded commit when the stored archive cannot be used."""
    if not commit:
        return False
    try:
        git_env = build_git_env(git_url, actor_sub)
        for argv in (
            ["git", "init", "--quiet", str(destination)],
            ["git", "-C", str(destination), "remote", "add", "origin", git_url],
        ):
            result = git_ops.run_git(
                argv, capture_output=True, text=True, timeout=_GIT_INIT_TIMEOUT_SECONDS
            )
            if result.returncode != 0:
                return False
        git_ops.fetch_specific_sha(destination, "origin", commit, env=git_env)
        git_ops.checkout_detached(destination, commit, env=git_env)
    except (GitCommandError, subprocess.TimeoutExpired, ValueError):
        return False
    return True


def _source_acquirer(
    facade: "CodeKBService",
    space_id: str,
    status: dict[str, Any],
    checkpoint: AnalysisCheckpoint,
    source_dir: Path,
    resume: AnalysisResumeState | None,
) -> Callable[[], dict[str, Any] | None]:
    """How the resumed run gets its source: acquire again, or restore what the first run stored."""
    is_git = checkpoint.source_kind == "git"
    if resume is None or "acquire" not in checkpoint.completed_phases:
        if is_git:
            return lambda: facade._acquire_source_git(
                space_id,
                source_dir,
                status["git_url"],
                checkpoint.branch_requested,
                actor_sub=checkpoint.actor_sub,
            )
        return lambda: _acquire_upload_again(facade, space_id, source_dir, status)

    recorded = checkpoint.acquire or {}

    def restore() -> dict[str, Any] | None:
        # Once the knowledge base is exported only the stored archive is needed: summarization
        # reads the source through the provider, which hydrates its cache from that archive.
        if "analyze" in checkpoint.completed_phases:
            reason = _stored_archive_is_recorded(
                facade.kb_manager, space_id, recorded["source_archive_etag"]
            )
        else:
            reason = restore_source(
                facade.kb_manager, space_id, source_dir, recorded["source_archive_etag"]
            )
        if reason is not None and is_git:
            discard_directory(source_dir)
            source_dir.mkdir(parents=True, exist_ok=True)
            fetched = _fetch_recorded_commit(
                status["git_url"], recorded["git_commit_hash"], checkpoint.actor_sub, source_dir
            )
            reason = None if fetched else "fetch_failed"
            if fetched:
                # The space keeps reading its source from the archive, which is gone or not the recorded one.
                facade.source_acquisition._upload_source_archive(space_id, source_dir)
        if reason is not None:
            logger.warning(
                "analysis.resume.source_unavailable",
                extra={"space_id": space_id, "reason": reason},
            )
            facade.analysis_pipeline._end_failed(
                space_id, SOURCE_UNAVAILABLE_ERROR, failure_reason=RESUME_SOURCE_UNAVAILABLE
            )
            return None
        if is_git:
            return {
                "git_url": status["git_url"],
                "git_commit_hash": recorded["git_commit_hash"],
                "branch": recorded["branch"],
            }
        return {"source_type": "upload", "space_name": status.get("space_name")}

    return restore


def _acquire_upload_again(
    facade: "CodeKBService", space_id: str, source_dir: Path, status: dict[str, Any]
) -> dict[str, Any] | None:
    """Extract the upload zip again; it is deleted only after the source archive is stored."""
    try:
        facade.kb_manager.s3_client.head_object(
            Bucket=facade.kb_manager._get_s3_bucket(), Key=facade._upload_s3_key(space_id)
        )
    except ClientError:
        logger.warning(
            "analysis.resume.source_unavailable",
            extra={"space_id": space_id, "reason": "archive_missing"},
        )
        facade.analysis_pipeline._end_failed(
            space_id, SOURCE_UNAVAILABLE_ERROR, failure_reason=RESUME_SOURCE_UNAVAILABLE
        )
        return None
    return facade._acquire_source_upload(space_id, source_dir, status.get("space_name"))


def _is_resumable(status: dict[str, Any] | None) -> bool:
    """An analysis still marked running, or recorded failed by a shutdown that handed it over."""
    if status is None:
        return False
    return status.get("status") in ("ANALYZING", "SUMMARIZING") or (
        status.get("status") == "FAILED" and bool(status.get("resume_pending"))
    )


def _resumed_status(status: dict[str, Any], phase_status: str) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    kept = {
        field: value
        for field, value in status.items()
        if field not in ("error", "failure_reason", "resume_pending", "stop_reason", "stopped_at")
    }
    return {**kept, "status": phase_status, "resumed": True, "resumed_at": now, "updated_at": now}


def _discard_checkpoint(facade: "CodeKBService", space_id: str, state: AnalysisResumeState) -> None:
    writer = CheckpointWriter(
        facade.space_lock.store, space_id, state.checkpoint.run_id, kind=ANALYSIS_KIND
    )
    writer.adopt(state.checkpoint)
    writer.discard()


def _discard_unrecorded_knowledge_base(facade: "CodeKBService", space_id: str) -> None:
    """Remove a knowledge base exported by a run that did not record its analyze phase.

    ``analyze_space`` would load it instead of parsing, with statistics of another run.
    """
    kb_manager = facade.kb_manager
    kb_manager.s3_client.delete_object(
        Bucket=kb_manager._get_s3_bucket(), Key=kb_manager._get_s3_key(space_id)
    )


def resume_analysis(facade: "CodeKBService", space_id: str, lease: "LockLease") -> None:
    """Continue the interrupted first analysis of a space whose expired lease this replica took over.

    Returns once the run is submitted; the run then keeps the lease renewed and releases it.
    A space that is not resumable, or has resume switched off, has its checkpoint discarded and
    its lock released. A stop requested while the run waited for this resume ends it FAILED with
    stop_reason stopped, with no pipeline slot and no model call. A checkpoint of other code is
    discarded and the analysis starts again from the beginning. With every pipeline slot taken
    the lease is let run out, so the next sweep tries again.
    """
    lock = facade.space_lock
    state = CheckpointLoader(lock.store, space_id).load_analysis()
    if state is not None and facade._read_status(space_id) is not None:
        record_interrupted_usage(facade, space_id, state.usage)
    status = facade._read_status(space_id)
    if state is None or not _is_resumable(status):
        logger.info("analysis.resume.nothing_to_resume", extra={"space_id": space_id})
        if state is not None:
            _discard_checkpoint(facade, space_id, state)
        lock.release(lease)
        return
    assert status is not None
    checkpoint = state.checkpoint
    if lease.record.stop_requested:
        logger.info("analysis.resume.stopped", extra={"space_id": space_id})
        facade.analysis_pipeline.end_stopped(space_id)
        _discard_checkpoint(facade, space_id, state)
        lock.release(lease)
        return
    if not require_config("analysis.resume.enabled"):
        logger.info("analysis.resume.disabled", extra={"space_id": space_id})
        facade.analysis_pipeline._end_failed(
            space_id, "The analysis was interrupted.", failure_reason="lease_expired"
        )
        _discard_checkpoint(facade, space_id, state)
        lock.release(lease)
        return
    resume: AnalysisResumeState | None = state
    if checkpoint.code_fingerprint != code_fingerprint():
        logger.warning("analysis.resume.fingerprint_mismatch", extra={"space_id": space_id})
        _discard_checkpoint(facade, space_id, state)
        resume = None
        set_recorded_usage_aside(facade, space_id)
        status = facade._read_status(space_id)
        assert status is not None
    if resume is None or "analyze" not in checkpoint.completed_phases:
        _discard_unrecorded_knowledge_base(facade, space_id)
    analyze_completed = resume is not None and "analyze" in checkpoint.completed_phases
    parameters = checkpoint.run_parameters
    summarize = bool(parameters["summarize"])
    source_dir = facade._analysis_work_path(space_id)
    operation = "analysis" if checkpoint.source_kind == "git" else "upload_analysis"
    try:
        with pipeline_pool().reserve(operation, space_id) as slot:
            facade._write_status(
                space_id,
                _resumed_status(
                    status, "SUMMARIZING" if analyze_completed and summarize else "ANALYZING"
                ),
            )
            logger.info(
                "analysis.resume",
                extra={
                    "space_id": space_id,
                    "run_id": checkpoint.run_id,
                    "from_phase": _first_phase_to_run(checkpoint)
                    if resume is not None
                    else "acquire",
                },
            )
            with facade._undo_unless_submitted(
                slot, lambda: facade._write_status(space_id, status)
            ):
                run_locked(
                    lock,
                    lease,
                    slot,
                    facade.analysis_pipeline._run_pipeline,
                    space_id,
                    source_dir,
                    summarize,
                    bool(parameters["omit_low_business_relevance"]),
                    _source_acquirer(facade, space_id, status, checkpoint, source_dir, resume),
                    resume=resume,
                    stoppable=True,
                )
    except PipelineCapacityError:
        logger.warning("analysis.resume.deferred_pool_full", extra={"space_id": space_id})
        lock.expire(lease)


def _first_phase_to_run(checkpoint: AnalysisCheckpoint) -> str:
    if "analyze" in checkpoint.completed_phases:
        return "summarize"
    return "analyze" if "acquire" in checkpoint.completed_phases else "acquire"
