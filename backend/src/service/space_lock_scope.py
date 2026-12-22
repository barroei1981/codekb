"""Pairs every acquire of the space lock with its release for operations that run in the background."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from ..analysis.errors import LockLost
from .pipeline_pool import PipelineSlot
from .space_lock import LeaseKeeper, LockLease, RunControl, SpaceLock

logger = logging.getLogger(__name__)


@contextmanager
def lock_held_until_submitted(
    lock: SpaceLock, space_id: str, operation: str
) -> Iterator[LockLease]:
    """Take the lock; give it back if the block raises before the job was handed to ``run_locked``."""
    lease = lock.acquire(space_id, operation)
    try:
        yield lease
    except BaseException:
        lock.release(lease)
        raise


def run_locked(
    lock: SpaceLock,
    lease: LockLease,
    slot: PipelineSlot,
    job: Callable[..., None],
    *args: Any,
    stoppable: bool = False,
    **kwargs: Any,
) -> None:
    """Submit ``job`` on the pool slot; the lease is kept renewed while it runs and released after.

    A ``stoppable`` job receives the run's ``RunControl`` as its ``control`` keyword.

    If the thread cannot start, ``submit`` raises and the lease stays with the caller's
    ``lock_held_until_submitted`` block, which releases it.
    """
    slot.submit(_run_holding_lease, lock, lease, stoppable, job, args, kwargs)


def _run_holding_lease(
    lock: SpaceLock,
    lease: LockLease,
    stoppable: bool,
    job: Callable[..., None],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> None:
    keeper = LeaseKeeper(lock, lease)
    keeper.start()
    try:
        if stoppable:
            kwargs["control"] = RunControl(lock, lease, keeper, poll_seconds=lock.stop_poll_seconds)
        job(*args, **kwargs)
    except LockLost:
        # Raised by a status write after the lock was surrendered at shutdown: the run is over.
        logger.info("run.lease_lost space=%s", lease.space_id)
    finally:
        keeper.stop()
        lock.release(keeper.lease)


class LocksHeldAcrossCalls:
    """Locks that one call takes and a later call, on another thread, gives back.

    A delete is marked on the request thread and runs on a background task; the lease is
    kept renewed in between and until ``release`` is called.
    """

    def __init__(self) -> None:
        self._held: dict[str, tuple[SpaceLock, LeaseKeeper]] = {}

    def holds(self, space_id: str) -> bool:
        return space_id in self._held

    def take(self, lock: SpaceLock, space_id: str, operation: str) -> None:
        keeper = LeaseKeeper(lock, lock.acquire(space_id, operation))
        keeper.start()
        self._held[space_id] = (lock, keeper)

    def release(self, space_id: str) -> None:
        held = self._held.pop(space_id, None)
        if held is not None:
            lock, keeper = held
            keeper.stop()
            lock.release(keeper.lease)
