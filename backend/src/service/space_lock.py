"""Space lock: one lease per space in the KB bucket that serialises every operation changing it.

``spaces/{space_id}/lock.json`` is created with If-None-Match, then renewed, flagged and
released with If-Match. A lease whose ``expires_at`` has passed can be taken over, and only
one taker's If-Match succeeds, so a crashed holder never blocks a space for longer than the
lease. Replicas share nothing but the bucket (IREQ-1, ADR-1).
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from functools import cache
from typing import Any

from ..analysis.errors import LockLost, RunStopped
from ..core.config import get_positive_int
from ..core.logging_utils import ConfigurationError
from ..persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from .errors import SpaceBusyError, SpaceLockUnavailableError

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
OPERATIONS = frozenset({"analysis", "upload_analysis", "refresh", "overview", "settings", "delete"})
_MAX_REPLICA_ID_LENGTH = 128
_MAX_ATTEMPTS = 3
_EPOCH = datetime.fromtimestamp(0, tz=timezone.utc)
_NEVER_EXPIRES = datetime.max.replace(tzinfo=timezone.utc)
_BOOT_ID = uuid.uuid4().hex
_KEEPER_STOP_TIMEOUT_SECONDS = 2
LEASE_MARKER_PREFIX = "run-leases/"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _lock_key(space_id: str) -> str:
    return f"spaces/{space_id}/lock.json"


def lease_marker_key(space_id: str) -> str:
    """Where a space's lease is listed for the sweeper; outside ``spaces/`` so it never makes a space."""
    return f"{LEASE_MARKER_PREFIX}{space_id}.json"


@cache
def current_replica_id() -> str:
    """Host name, process id and a per-boot suffix: distinct for every process, never a person."""
    suffix = f"-{os.getpid()}-{_BOOT_ID[:8]}"
    host = socket.gethostname()[: _MAX_REPLICA_ID_LENGTH - len(suffix)]
    return f"{host}{suffix}"


@dataclass(frozen=True)
class LockRecord:
    operation: str
    replica_id: str
    run_id: str
    acquired_at: datetime
    renewed_at: datetime
    expires_at: datetime
    stop_requested: bool = False
    follow_up_requested: bool = False
    checkpoint: bool = False
    schema_version: int = SCHEMA_VERSION

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "operation": self.operation,
            "holder": {"replica_id": self.replica_id, "run_id": self.run_id},
            "acquired_at": self.acquired_at.isoformat(),
            "renewed_at": self.renewed_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "stop_requested": self.stop_requested,
            "follow_up_requested": self.follow_up_requested,
            "checkpoint": self.checkpoint,
        }

    @classmethod
    def from_json(cls, body: dict[str, Any]) -> LockRecord:
        """Parse a lock body. A schema this build does not know reads as held, never expired."""
        if body.get("schema_version") != SCHEMA_VERSION:
            return cls(
                operation=str(body.get("operation", "unknown")),
                replica_id="unknown",
                run_id="unknown",
                acquired_at=_EPOCH,
                renewed_at=_EPOCH,
                expires_at=_NEVER_EXPIRES,
                schema_version=int(body.get("schema_version", 0)),
            )
        holder = body["holder"]
        return cls(
            operation=body["operation"],
            replica_id=holder["replica_id"],
            run_id=holder["run_id"],
            acquired_at=datetime.fromisoformat(body["acquired_at"]),
            renewed_at=datetime.fromisoformat(body["renewed_at"]),
            expires_at=datetime.fromisoformat(body["expires_at"]),
            stop_requested=body.get("stop_requested", False),
            follow_up_requested=body.get("follow_up_requested", False),
            checkpoint=body.get("checkpoint", False),
        )

    def is_expired(self, now: datetime) -> bool:
        return self.expires_at < now


@dataclass
class LockLease:
    space_id: str
    record: LockRecord
    etag: str


class SpaceLock:
    """Acquires, renews, flags, takes over and releases the per-space lease."""

    def __init__(
        self,
        store: ConditionalObjectStore,
        *,
        lease_seconds: int,
        renew_seconds: int,
        stop_poll_seconds: int,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        if lease_seconds <= 2 * renew_seconds:
            raise ConfigurationError(
                f"coordination.lock.lease_seconds ({lease_seconds}) must be more than twice "
                f"coordination.lock.renew_seconds ({renew_seconds})"
            )
        self._store = store
        self.lease_seconds = lease_seconds
        self.renew_seconds = renew_seconds
        self.stop_poll_seconds = stop_poll_seconds
        self._clock = clock
        # The leases this process holds, so shutdown can find the runs it must hand over.
        self._held_guard = threading.Lock()
        self._held: dict[str, LockLease] = {}
        self._surrendered: set[str] = set()
        self._frozen = False
        # Called with the space id after a lock that carried a follow-up request is released.
        self.follow_up_starter: Callable[[str], None] | None = None

    @classmethod
    def from_config(cls, kb_manager: KnowledgeBaseManager) -> SpaceLock:
        store = ConditionalObjectStore(kb_manager.s3_client, kb_manager._get_s3_bucket())
        return cls(
            store,
            lease_seconds=get_positive_int("coordination.lock.lease_seconds"),
            renew_seconds=get_positive_int("coordination.lock.renew_seconds"),
            stop_poll_seconds=get_positive_int("coordination.lock.stop_poll_seconds"),
        )

    @property
    def store(self) -> ConditionalObjectStore:
        return self._store

    def now(self) -> datetime:
        """The moment leases are judged against."""
        return self._clock()

    def acquire(self, space_id: str, operation: str, run_id: str | None = None) -> LockLease:
        """Take the lock on a free or expired space; refuse naming the holder otherwise."""
        run_id = run_id or uuid.uuid4().hex
        if self._frozen:
            raise SpaceLockUnavailableError()
        try:
            return self._acquire(space_id, operation, run_id)
        except ConditionalStoreError as error:
            logger.error("space_lock.unavailable space=%s error=%s", space_id, error)
            raise SpaceLockUnavailableError() from error

    def _acquire(self, space_id: str, operation: str, run_id: str) -> LockLease:
        for _ in range(_MAX_ATTEMPTS):
            record = self._new_record(operation, run_id)
            etag = self._store.create_json(_lock_key(space_id), record.to_json())
            if etag is not None:
                logger.info(
                    "space_lock.acquired space=%s operation=%s run=%s", space_id, operation, run_id
                )
                lease = LockLease(space_id, record, etag)
                self._track(lease)
                return lease
            held = self._read(space_id)
            if held is None:
                continue
            holder, _ = held
            if not holder.is_expired(self._clock()):
                logger.warning(
                    "space_lock.refused space=%s held_by=%s since=%s",
                    space_id,
                    holder.operation,
                    holder.acquired_at.isoformat(),
                )
                raise SpaceBusyError(
                    space_id, operation=holder.operation, since=holder.acquired_at.isoformat()
                )
            lease = self.take_over_expired(space_id, operation, run_id)
            if lease is not None:
                return lease
        raise SpaceLockUnavailableError()

    def take_over_expired(
        self, space_id: str, operation: str, run_id: str, *, carry_stop_request: bool = False
    ) -> LockLease | None:
        """Replace an expired lease. None when it is not expired or another replica won.

        A run taken over to be resumed keeps a stop that was requested while it was waiting for
        its resume; for any other take-over the stop belonged to a run that no longer exists.
        """
        self._check_operation(operation)
        if self._frozen:
            return None
        held = self._read(space_id)
        if held is None:
            return None
        previous, etag = held
        if not previous.is_expired(self._clock()):
            return None
        record = self._new_record(operation, run_id)
        if carry_stop_request:
            record = replace(record, stop_requested=previous.stop_requested)
        new_etag = self._store.replace_json(_lock_key(space_id), record.to_json(), etag)
        if new_etag is None:
            return None
        logger.warning(
            "space_lock.taken_over space=%s previous_replica=%s", space_id, previous.replica_id
        )
        lease = LockLease(space_id, record, new_etag)
        self._track(lease)
        return lease

    def renew(self, lease: LockLease) -> LockLease:
        """Extend the lease. Raises LockLost when another run holds or deleted the lock."""
        now = self._clock()

        def extend(record: LockRecord) -> LockRecord:
            # Checked on every attempt: a renewal racing the hand-over must not undo it.
            if lease.record.run_id in self._surrendered:
                raise LockLost(f"lease on space '{lease.space_id}' was surrendered at shutdown")
            return replace(
                record, renewed_at=now, expires_at=now + timedelta(seconds=self.lease_seconds)
            )

        renewed = self._update(lease.space_id, extend, run_id=lease.record.run_id)
        if renewed is None:
            logger.error("space_lock.lost space=%s run=%s", lease.space_id, lease.record.run_id)
            raise LockLost(f"lease on space '{lease.space_id}' is no longer held")
        self._write_marker(renewed)
        return renewed

    def release(self, lease: LockLease) -> bool:
        """Delete the lock if this run still holds it. False when it was already lost.

        A lock that carried a follow-up request hands it to ``follow_up_starter`` once deleted.
        """
        if lease.record.run_id in self._surrendered:
            return False
        removed = self._remove(lease)
        if removed is not None and removed.follow_up_requested and self.follow_up_starter:
            self.follow_up_starter(lease.space_id)
        return removed is not None

    def _delete(self, lease: LockLease) -> bool:
        return self._remove(lease) is not None

    def _remove(self, lease: LockLease) -> LockRecord | None:
        """Delete the lock if this run still holds it; the record that was deleted, else None."""
        with self._held_guard:
            self._held.pop(lease.record.run_id, None)
        try:
            for _ in range(_MAX_ATTEMPTS):
                held = self._read(lease.space_id)
                if held is None or held[0].run_id != lease.record.run_id:
                    return None
                if self._store.delete_if_match(_lock_key(lease.space_id), held[1]):
                    logger.info(
                        "space_lock.released space=%s run=%s", lease.space_id, lease.record.run_id
                    )
                    self._delete_marker(lease.space_id)
                    return held[0]
        except ConditionalStoreError as error:
            logger.error(
                "space_lock.release_failed space=%s run=%s error=%s; the lease expires on its own",
                lease.space_id,
                lease.record.run_id,
                error,
            )
        return None

    def peek(self, space_id: str) -> LockRecord | None:
        """The current lock record of a space, or None when it is free."""
        held = self._read(space_id)
        return held[0] if held is not None else None

    def request_stop(self, space_id: str) -> str | None:
        """Ask the holder to stop. Returns its operation, or None when nothing holds the lock.

        A lease that ran out while holding a resume checkpoint counts as held: its run is waiting
        to be resumed, and the replica that takes it over sees the request.
        """
        updated = self._update(
            space_id,
            lambda record: replace(record, stop_requested=True),
            include_pending_resume=True,
        )
        return updated.record.operation if updated is not None else None

    def request_follow_up(self, space_id: str) -> bool:
        """Ask the holder to run once more when it finishes. False when nothing holds the lock."""
        updated = self._update(space_id, lambda record: replace(record, follow_up_requested=True))
        return updated is not None

    def mark_checkpoint(self, lease: LockLease) -> LockLease:
        """Record that this run wrote a resume checkpoint. Raises LockLost if the lock moved on."""
        marked = self._update(
            lease.space_id,
            lambda record: replace(record, checkpoint=True),
            run_id=lease.record.run_id,
        )
        if marked is None:
            raise LockLost(f"lease on space '{lease.space_id}' is no longer held")
        return marked

    def expire(self, lease: LockLease) -> None:
        """Let the lease run out at once, so the next sweep takes the run over again."""
        self._update(
            lease.space_id,
            lambda record: replace(record, expires_at=self._clock()),
            run_id=lease.record.run_id,
        )

    def held_leases(self) -> list[LockLease]:
        """The leases this process took and has not released, as they were when taken."""
        with self._held_guard:
            return list(self._held.values())

    def freeze_local_runs(self) -> None:
        """Refuse every acquire and take-over from now on; this replica is going away."""
        self._frozen = True

    def surrender(self, lease: LockLease, *, hand_over: bool) -> None:
        """Give the run's lock up at shutdown, for good.

        The run's own threads can no longer renew or release it. With ``hand_over`` the lock
        stays, expired, with the run's checkpoint flag, so another replica takes it over at
        once; otherwise it is deleted.
        """
        with self._held_guard:
            self._surrendered.add(lease.record.run_id)
        if hand_over:
            self.expire(lease)
        else:
            self._delete(lease)

    def _track(self, lease: LockLease) -> None:
        with self._held_guard:
            self._held[lease.record.run_id] = lease
        self._write_marker(lease)

    def _write_marker(self, lease: LockLease) -> None:
        body = {
            "schema_version": SCHEMA_VERSION,
            "space_id": lease.space_id,
            "run_id": lease.record.run_id,
            "operation": lease.record.operation,
            "expires_at": lease.record.expires_at.isoformat(),
        }
        try:
            self._store.put_json(lease_marker_key(lease.space_id), body)
        except ConditionalStoreError as error:
            # Without its marker a lease is only found when the space is next touched.
            logger.warning("space_lock.marker_failed space=%s error=%s", lease.space_id, error)

    def _delete_marker(self, space_id: str) -> None:
        try:
            self._store.delete(lease_marker_key(space_id))
        except ConditionalStoreError as error:
            logger.warning("space_lock.marker_failed space=%s error=%s", space_id, error)

    @contextmanager
    def hold(self, space_id: str, operation: str, run_id: str | None = None) -> Iterator[LockLease]:
        """Hold the lock for the duration of the block, keeping the lease renewed."""
        lease = self.acquire(space_id, operation, run_id)
        keeper = LeaseKeeper(self, lease)
        keeper.start()
        try:
            yield lease
        finally:
            keeper.stop()
            self.release(keeper.lease)

    def _new_record(self, operation: str, run_id: str) -> LockRecord:
        self._check_operation(operation)
        now = self._clock()
        return LockRecord(
            operation=operation,
            replica_id=current_replica_id(),
            run_id=run_id,
            acquired_at=now,
            renewed_at=now,
            expires_at=now + timedelta(seconds=self.lease_seconds),
        )

    @staticmethod
    def _check_operation(operation: str) -> None:
        if operation not in OPERATIONS:
            raise ValueError(f"unknown lock operation: {operation!r}")

    def _read(self, space_id: str) -> tuple[LockRecord, str] | None:
        stored = self._store.read_json(_lock_key(space_id))
        if stored is None:
            return None
        body, etag = stored
        try:
            return LockRecord.from_json(body), etag
        except (KeyError, TypeError, ValueError) as error:
            raise ConditionalStoreError(
                f"unreadable lock record for '{space_id}': {error}"
            ) from error

    def _update(
        self,
        space_id: str,
        change: Callable[[LockRecord], LockRecord],
        *,
        run_id: str | None = None,
        include_pending_resume: bool = False,
    ) -> LockLease | None:
        """Read-modify-write the record, retrying when another writer changed it meanwhile.

        With ``run_id`` the record must belong to that run (an expired lease still counts
        while nobody took it over). Without it any live lease is updated, and with
        ``include_pending_resume`` also an expired one that holds a checkpoint. None when no
        matching lease exists or the record is of a schema this build must not rewrite.
        """
        for _ in range(_MAX_ATTEMPTS):
            held = self._read(space_id)
            if held is None:
                return None
            record, etag = held
            if record.schema_version != SCHEMA_VERSION:
                return None
            if run_id is not None:
                if record.run_id != run_id:
                    return None
            elif record.is_expired(self._clock()) and not (
                include_pending_resume and record.checkpoint
            ):
                return None
            updated = change(record)
            new_etag = self._store.replace_json(_lock_key(space_id), updated.to_json(), etag)
            if new_etag is not None:
                return LockLease(space_id, updated, new_etag)
        raise ConditionalStoreError(f"lock of space '{space_id}' kept changing during an update")


class LeaseKeeper(threading.Thread):
    """Renews a lease every ``renew_seconds`` until stopped or until the lease is lost."""

    def __init__(self, lock: SpaceLock, lease: LockLease) -> None:
        super().__init__(name=f"lease-keeper-{lease.space_id}", daemon=True)
        self._lock = lock
        self._lease = lease
        self._stopping = threading.Event()
        self.lost = threading.Event()

    @property
    def lease(self) -> LockLease:
        return self._lease

    def run(self) -> None:
        while not self._stopping.wait(self._lock.renew_seconds):
            if not self.renew_once():
                return

    def renew_once(self) -> bool:
        """Renew the lease. False once it is lost, either taken over or run out unrenewed."""
        try:
            self._lease = self._lock.renew(self._lease)
        except LockLost:
            self.lost.set()
            return False
        except ConditionalStoreError as error:
            logger.warning("space_lock.renew_failed space=%s error=%s", self._lease.space_id, error)
            if self._lock._clock() >= self._lease.record.expires_at:
                logger.error(
                    "space_lock.lost space=%s run=%s",
                    self._lease.space_id,
                    self._lease.record.run_id,
                )
                self.lost.set()
                return False
        return True

    def stop(self) -> None:
        self._stopping.set()
        if self.is_alive():
            self.join(timeout=_KEEPER_STOP_TIMEOUT_SECONDS)


class RunControl:
    """What a running pipeline checks at its safe points: still the holder, not asked to stop."""

    def __init__(
        self, lock: SpaceLock, lease: LockLease, keeper: LeaseKeeper, *, poll_seconds: int
    ) -> None:
        self._lock = lock
        self._initial_lease = lease
        self._keeper = keeper
        self._poll_seconds = poll_seconds
        self._last_poll = float("-inf")

    @property
    def lease(self) -> LockLease:
        return self._keeper.lease

    def mark_checkpoint(self) -> None:
        """Flag the lock as holding a resume checkpoint. Raises LockLost if the lock moved on."""
        try:
            self._lock.mark_checkpoint(self.lease)
        except ConditionalStoreError as error:
            # Without the flag a sweeper cannot resume this run; it still ends as an expired one.
            logger.warning(
                "space_lock.mark_checkpoint_failed space=%s error=%s",
                self._initial_lease.space_id,
                error,
            )

    def checkpoint(self, safe_point: str) -> None:
        """Raise LockLost when the lease is gone, RunStopped when a stop was requested."""
        lease = self._initial_lease
        if self._keeper.lost.is_set():
            raise LockLost(f"lease on space '{lease.space_id}' was lost before '{safe_point}'")
        now = time.monotonic()
        if now - self._last_poll < self._poll_seconds:
            return
        self._last_poll = now
        try:
            record = self._lock.peek(lease.space_id)
        except ConditionalStoreError as error:
            logger.warning("space_lock.poll_failed space=%s error=%s", lease.space_id, error)
            return
        if record is None or record.run_id != lease.record.run_id:
            raise LockLost(f"lease on space '{lease.space_id}' was lost before '{safe_point}'")
        if record.stop_requested:
            raise RunStopped(safe_point)
