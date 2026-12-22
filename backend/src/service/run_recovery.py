"""Ending runs whose replica is going away: the shutdown marking, and later the expired-lease sweep.

A run that holds a checkpoint is handed over, so another replica resumes it; any other run is
recorded failed and its lock released.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait
from typing import TYPE_CHECKING

from ..core.config import get_positive_int, require_config
from .space_lock import LockLease, SpaceLock
from .space_runs import STOPPABLE_OPERATIONS
from .space_status_store import SpaceStatusStore

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = logging.getLogger(__name__)

SHUTDOWN_REASON = "shutdown"
_MAX_MARKING_THREADS = 16


def resume_enabled(operation: str) -> bool:
    """Whether a run of this operation that wrote a checkpoint is continued by another replica."""
    return bool(
        require_config(
            "refresh.resume.enabled" if operation == "refresh" else "analysis.resume.enabled"
        )
    )


class ShutdownMarker:
    """Records every analysis and refresh this replica still holds as failed, within a deadline."""

    def __init__(
        self, lock: SpaceLock, status_store: SpaceStatusStore, *, deadline_seconds: float
    ) -> None:
        self._lock = lock
        self._status_store = status_store
        self._deadline_seconds = deadline_seconds

    def mark_all(self) -> int:
        """Mark the held runs in parallel; the number marked. Never raises."""
        started = time.monotonic()
        marked = 0
        try:
            self._lock.freeze_local_runs()
            leases = [
                lease
                for lease in self._lock.held_leases()
                if lease.record.operation in STOPPABLE_OPERATIONS
            ]
            if leases:
                marked = self._mark_in_parallel(leases)
        except Exception:
            logger.error("shutdown.mark.failed", exc_info=True)
        logger.info(
            "shutdown.mark.done marked=%d elapsed_s=%.1f", marked, time.monotonic() - started
        )
        return marked

    def _mark_in_parallel(self, leases: list[LockLease]) -> int:
        executor = ThreadPoolExecutor(max_workers=min(_MAX_MARKING_THREADS, len(leases)))
        futures = [executor.submit(self._mark_one, lease) for lease in leases]
        finished, unfinished = wait(futures, timeout=self._deadline_seconds)
        executor.shutdown(wait=False, cancel_futures=True)
        if unfinished:
            logger.error("shutdown.mark.deadline_exceeded unfinished=%d", len(unfinished))
        return sum(1 for future in finished if future.result())

    def _mark_one(self, lease: LockLease) -> bool:
        """Mark one run. False when the lock was no longer this run's or the store failed."""
        space_id, operation = lease.space_id, lease.record.operation
        outcome = "failed"
        try:
            self._status_store.freeze_space(space_id)
            record = self._lock.peek(space_id)
            if record is None or record.run_id != lease.record.run_id:
                outcome = "lock_lost"
                return False
            hand_over = record.checkpoint and resume_enabled(operation)
            self._status_store.record_interrupted(
                space_id,
                operation,
                interrupted="interrupted by container shutdown",
                failure_reason=SHUTDOWN_REASON,
                resume_pending=hand_over,
            )
            self._lock.surrender(lease, hand_over=hand_over)
            outcome = "handed_over" if hand_over else "released"
            return True
        except Exception:
            logger.error("shutdown.mark.run_failed space=%s", space_id, exc_info=True)
            return False
        finally:
            logger.warning(
                "shutdown.mark space=%s run=%s operation=%s outcome=%s",
                space_id,
                lease.record.run_id,
                operation,
                outcome,
            )


def mark_runs_interrupted(service: "CodeKBService") -> int:
    """Shutdown hook: mark the runs of this replica. A service that never built its lock holds none."""
    lock = vars(service).get("space_lock")
    if lock is None:
        return 0
    marker = ShutdownMarker(
        lock,
        service.status_store,
        deadline_seconds=get_positive_int("coordination.shutdown.deadline_seconds"),
    )
    return marker.mark_all()
