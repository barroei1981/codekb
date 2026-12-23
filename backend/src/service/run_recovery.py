"""Ending runs whose replica is gone: the shutdown marking and the expired-lease sweep.

A run that holds a checkpoint is handed over, so another replica resumes it; any other run is
recorded failed and its lock released.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from ..core.config import get_positive_int, require_config
from .space_lock import LEASE_MARKER_PREFIX, LockLease, SpaceLock
from .space_runs import STOPPABLE_OPERATIONS
from .space_status_store import SpaceStatusStore

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = logging.getLogger(__name__)

SHUTDOWN_REASON = "shutdown"
LEASE_EXPIRED_REASON = "lease_expired"
_MAX_MARKING_THREADS = 16
# A marking thread can outlive mark_all, which waits no longer than the deadline.
MARKING_THREAD_NAME_PREFIX = "codekb-shutdown-mark"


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
        executor = ThreadPoolExecutor(
            max_workers=min(_MAX_MARKING_THREADS, len(leases)),
            thread_name_prefix=MARKING_THREAD_NAME_PREFIX,
        )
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


@dataclass(frozen=True)
class SweepReport:
    examined: int = 0
    marked_failed: int = 0
    resumed: int = 0
    skipped_live: int = 0


class LeaseSweeper:
    """Finds the leases that ran out and ends or resumes the runs they belonged to.

    Several replicas may sweep at once: only the one whose take-over of an expired lease
    succeeds acts on it.
    """

    name = "lease_sweeper"

    def __init__(
        self,
        lock: SpaceLock,
        status_store: SpaceStatusStore,
        resume: Callable[[str, LockLease], None] | None,
        *,
        clock: Callable[[], datetime],
        interval_seconds: int,
    ) -> None:
        self._lock = lock
        self._status_store = status_store
        self._resume = resume
        self._clock = clock
        self.interval_seconds = interval_seconds

    def run_once(self) -> None:
        self.sweep_once()

    def sweep_once(self) -> SweepReport:
        """Sweep every listed lease once. A space that cannot be read is left for the next sweep."""
        counts = {"examined": 0, "marked_failed": 0, "resumed": 0, "skipped_live": 0}
        for key in self._lock.store.list_keys(LEASE_MARKER_PREFIX):
            space_id = key.removeprefix(LEASE_MARKER_PREFIX).removesuffix(".json")
            counts["examined"] += 1
            try:
                outcome = self._sweep_space(space_id, key)
            except Exception:
                logger.error("sweeper.space_failed space=%s", space_id, exc_info=True)
                continue
            if outcome is not None:
                counts[outcome] += 1
        logger.info(
            "sweeper.run examined=%d marked=%d resumed=%d",
            counts["examined"],
            counts["marked_failed"],
            counts["resumed"],
        )
        return SweepReport(**counts)

    def _sweep_space(self, space_id: str, marker_key: str) -> str | None:
        record = self._lock.peek(space_id)
        if record is None:
            self._lock.store.delete(marker_key)
            return None
        if not record.is_expired(self._clock()):
            return "skipped_live"
        resumable = (
            record.checkpoint
            and record.operation in STOPPABLE_OPERATIONS
            and self._resume is not None
        )
        # A resumed run keeps its id: the checkpoint and its run records are filed under it.
        lease = self._lock.take_over_expired(
            space_id,
            record.operation,
            record.run_id if resumable else uuid.uuid4().hex,
            carry_stop_request=resumable,
        )
        if lease is None:
            return None
        action = "resume" if resumable else "mark_failed"
        logger.warning(
            "sweeper.lease_expired space=%s operation=%s expired_at=%s action=%s",
            space_id,
            record.operation,
            record.expires_at.isoformat(),
            action,
        )
        if resumable:
            assert self._resume is not None
            self._resume(space_id, lease)
            return "resumed"
        self._status_store.record_interrupted(
            space_id,
            record.operation,
            interrupted=(
                "interrupted: the container running it stopped "
                f"(lease expired at {record.expires_at.isoformat()})"
            ),
            failure_reason=LEASE_EXPIRED_REASON,
            resume_pending=False,
        )
        self._lock.release(lease)
        return "marked_failed"


def lease_sweeper_for(service: "CodeKBService") -> LeaseSweeper:
    """The sweeper of this replica: it resumes checkpointed runs through the service."""

    def resume(space_id: str, lease: LockLease) -> None:
        if lease.record.operation == "refresh":
            service.space_runs.resume_refresh(space_id, lease)
        else:
            service.space_runs.resume_analysis(space_id, lease)

    return LeaseSweeper(
        service.space_lock,
        service.status_store,
        resume,
        clock=service.space_lock.now,
        interval_seconds=get_positive_int("coordination.sweeper.interval_seconds"),
    )
