"""Helpers shared by the jobs that start on the pipeline pool."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Callable, Iterator

from botocore.exceptions import ClientError

from ..core.logging_utils import get_logger
from .pipeline_pool import PipelineSlot

logger = get_logger(__name__)

# Recorded on the space or hyperspace when its job's thread could not start.
JOB_START_FAILED = (
    "The background job could not start because the server is short of "
    "resources. Try again in a few minutes."
)


@contextmanager
def undo_unless_submitted(slot: PipelineSlot, undo: Callable[[], None]) -> Iterator[None]:
    """Run ``undo`` if the block raises before or while submitting the job, then re-raise.

    Open this right after the ANALYZING, REFRESHING or overview ``in_progress``
    write, and submit the job as the block's last statement. Anything that
    raises in between leaves that record in progress with no worker behind it:
    an S3 error while deleting a prior overview's documents, or
    ``Thread.start()`` failing ("can't start new thread") when the OS is out of
    threads or memory. The pool returns the slot either way, but the record
    would stay in progress until it goes stale
    (``summarization.fail_after_stale_s``, 12h by default). ``undo`` writes it
    back to a state the user can act on. If ``undo`` itself fails, the
    original error still reaches the caller.
    """
    try:
        yield
    except Exception:
        # The API's catch-all handler logs the traceback; this names the job.
        logger.error(
            f"Pipeline could not start: kind={slot.kind}, target={slot.target}; "
            f"undoing its status write"
        )
        try:
            undo()
        except Exception:
            logger.exception(
                f"Could not undo the status write: kind={slot.kind}, "
                f"target={slot.target}. It stays in progress until it goes stale."
            )
        raise


def is_precondition_failed(err: ClientError) -> bool:
    """True when a conditional S3 write lost the race (another writer won)."""
    return err.response.get("Error", {}).get("Code") == "PreconditionFailed"
