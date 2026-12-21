"""Pairs every acquire of the space lock with its release for operations that run in the background."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager

from .pipeline_pool import PipelineSlot
from .space_lock import LeaseKeeper, LockLease, SpaceLock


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
    lock: SpaceLock, lease: LockLease, slot: PipelineSlot, job: Callable[[], None]
) -> None:
    """Submit ``job`` on the pool slot; the lease is kept renewed while it runs and released after.

    If the thread cannot start, ``submit`` raises and the lease stays with the caller's
    ``lock_held_until_submitted`` block, which releases it.
    """
    slot.submit(_run_holding_lease, lock, lease, job)


def _run_holding_lease(lock: SpaceLock, lease: LockLease, job: Callable[[], None]) -> None:
    keeper = LeaseKeeper(lock, lease)
    keeper.start()
    try:
        job()
    finally:
        keeper.stop()
        lock.release(keeper.lease)
