"""Records the descriptions a summarization stores, batch by batch, in the run's checkpoint."""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING, Any

from ...core.token_usage import TokenUsage

if TYPE_CHECKING:
    from ...service.codekb_service import CodeKBService
    from ...vector.topdown_summarizer import TopDownSummarizer
    from ..run_checkpoint import CheckpointWriter, ResumeState

logger = logging.getLogger(__name__)


class BatchRecorder:
    """Stands in for the service in a summarizer: it sees each description that is stored.

    Everything but ``index_component_description`` is the service's own. ``flush`` writes the
    descriptions stored since the last flush as one batch; a failure to write is logged and the
    summarization carries on.
    """

    def __init__(
        self,
        service: "CodeKBService",
        writer: CheckpointWriter,
        space_id: str,
        next_batch_seq: int = 0,
    ) -> None:
        self._service = service
        self._writer = writer
        self._space_id = space_id
        self._lock = threading.Lock()
        self._stored_since_flush: dict[str, str] = {}
        self._next_batch_seq = next_batch_seq

    def index_component_description(self, space_id: str, component_id: str, description: str) -> str:
        result = self._service.index_component_description(space_id, component_id, description)
        if result.startswith("Stored"):
            with self._lock:
                self._stored_since_flush[component_id] = description
        return result

    def __getattr__(self, name: str) -> Any:
        return getattr(self._service, name)

    def flush(self, usage: TokenUsage) -> None:
        """Write the descriptions stored since the last flush, with the usage spent so far."""
        with self._lock:
            batch, self._stored_since_flush = self._stored_since_flush, {}
            if not batch:
                return
            seq = self._next_batch_seq
            self._next_batch_seq += 1
        try:
            self._writer.batch_completed(seq, batch, usage)
        except Exception as error:
            # Recording is a convenience for a resume; it must never fail the summarization.
            logger.warning(
                "refresh.checkpoint.batch_failed",
                extra={"space_id": self._space_id, "error": str(error)},
            )


def restore_summarized(summarizer: "TopDownSummarizer", resume: ResumeState) -> None:
    """Count what an interrupted run already described as done, and the tokens it spent as spent."""
    summarizer._indexed_cache.update(resume.summarized)
    summarizer._description_cache.update(resume.summarized)
    summarizer.token_usage.merge(resume.usage)
