"""Progress records of a first analysis, so a replica can continue it after an interruption.

The source archive, the exported knowledge base and the stored descriptions are what the phases
leave behind; the checkpoint only names the phases that finished and the components already
described. A record that cannot be written is logged and never fails the run.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ..analysis.run_checkpoint import (
    ANALYSIS_KIND,
    AnalysisCheckpoint,
    CheckpointWriter,
    code_fingerprint,
)
from ..core.token_usage import TokenUsage

if TYPE_CHECKING:
    from .codekb_service import CodeKBService
    from .space_lock import RunControl

logger = logging.getLogger(__name__)


class AnalysisCheckpointRecorder:
    """Writes the progress records of one first analysis from inside its pipeline.

    A recorder whose checkpoint was never started records nothing, so a run without a lease
    uses the same calls.
    """

    def __init__(self, writer: CheckpointWriter) -> None:
        self._writer = writer
        self._lock = threading.Lock()
        self._next_batch_seq = 0
        self._recorded_usage = TokenUsage()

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
) -> AnalysisCheckpointRecorder:
    """The recorder of a run: it starts the checkpoint and flags the lock when the run has a lease."""
    if control is None:
        return AnalysisCheckpointRecorder(
            CheckpointWriter(facade.space_lock.store, space_id, "", kind=ANALYSIS_KIND)
        )
    status = facade._read_status(space_id) or {}
    source_kind = "git" if status.get("git_url") else "upload"
    now = datetime.now(timezone.utc).isoformat()
    writer = CheckpointWriter(
        facade.space_lock.store, space_id, control.lease.record.run_id, kind=ANALYSIS_KIND
    )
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
