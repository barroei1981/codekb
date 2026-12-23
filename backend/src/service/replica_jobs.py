"""Periodic jobs of one replica, and the claim that lets a daily job run once across replicas."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from datetime import date, datetime, time, timedelta, timezone
from functools import partial
from typing import TYPE_CHECKING, Protocol

from ..persistence.conditional_store import ConditionalObjectStore
from ..persistence.oauth_relay_store import OAuthRelayCleanup, OAuthRelayStore
from ..core.config import get_positive_int, require_config
from ..persistence.conditional_store import ConditionalStoreError
from .hyperspace_proposals import run_scheduled
from .refresh_schedules import scheduler_tick_for
from .retention import retention_job_for, retention_run_time
from .run_recovery import lease_sweeper_for
from .space_lock import current_replica_id

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = logging.getLogger(__name__)

_NO_JOB_DUE_WAIT_SECONDS = 3600.0


class PeriodicJob(Protocol):
    """Work a replica repeats; ``run_once`` blocks, so the runner calls it from a thread."""

    name: str
    interval_seconds: int

    def run_once(self) -> None: ...


class ReplicaJobRunner:
    """Runs each job every ``interval_seconds`` until stopped; a failing job is logged and kept."""

    def __init__(self, jobs: Sequence[PeriodicJob], *, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._stopping = asyncio.Event()
        started = clock()
        self._next_due = {
            job.name: started + timedelta(seconds=job.interval_seconds) for job in jobs
        }
        self._jobs = list(jobs)

    async def run_due(self) -> None:
        """Run every job whose time has come, one after the other, each in a worker thread."""
        for job in self._jobs:
            if self._clock() < self._next_due[job.name]:
                continue
            try:
                await asyncio.to_thread(job.run_once)
            except Exception:
                logger.error("replica_jobs.job_failed job=%s", job.name, exc_info=True)
            self._next_due[job.name] = self._clock() + timedelta(seconds=job.interval_seconds)

    async def run_forever(self) -> None:
        logger.info("replica_jobs.started jobs=%s", ",".join(job.name for job in self._jobs))
        while not self._stopping.is_set():
            await self.run_due()
            try:
                await asyncio.wait_for(
                    self._stopping.wait(), timeout=self._seconds_until_next_job()
                )
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stopping.set()

    def _seconds_until_next_job(self) -> float:
        if not self._next_due:
            return _NO_JOB_DUE_WAIT_SECONDS
        return max(0.0, (min(self._next_due.values()) - self._clock()).total_seconds())


def claim_daily(store: ConditionalObjectStore, job_name: str, day: date) -> bool:
    """True for the one replica that claims ``job_name`` for ``day``; the others get False."""
    claimed_at = datetime.now(timezone.utc).isoformat()
    body = {"replica_id": current_replica_id(), "claimed_at": claimed_at}
    return store.create_json(f"jobs/{job_name}/{day.isoformat()}.json", body) is not None


class DailyOutcome(Protocol):
    def to_json(self) -> dict[str, int]: ...


class DailyJob:
    """Runs work once a day on the one replica that claims the day, after run_at (UTC).

    The claim object records how the run ended. A failed run is not retried the same day.
    """

    def __init__(
        self,
        name: str,
        store: ConditionalObjectStore,
        run_at: time,
        work: Callable[[], DailyOutcome],
        *,
        clock: Callable[[], datetime],
        interval_seconds: int,
    ) -> None:
        self.name = name
        self.interval_seconds = interval_seconds
        self._store = store
        self._run_at = run_at
        self._work = work
        self._clock = clock
        self._last_attempted_day: date | None = None

    def run_once(self) -> None:
        now = self._clock()
        day = now.date()
        if now.time() < self._run_at or day == self._last_attempted_day:
            return
        self._last_attempted_day = day
        if not claim_daily(self._store, self.name, day):
            return
        try:
            outcome = self._work()
        except Exception:
            self._record_state(day, {"state": "failed"})
            raise
        self._record_state(day, {"state": "completed", "result": outcome.to_json()})

    def _record_state(self, day: date, fields: dict[str, object]) -> None:
        key = f"jobs/{self.name}/{day.isoformat()}.json"
        try:
            claim = self._store.read_json(key)
            if claim is not None:
                self._store.replace_json(key, {**claim[0], **fields}, claim[1])
        except ConditionalStoreError:
            logger.warning("replica_jobs.record_failed job=%s", self.name, exc_info=True)


def periodic_jobs(service: "CodeKBService") -> list[PeriodicJob]:
    """The jobs this replica runs on a timer."""
    jobs: list[PeriodicJob] = [lease_sweeper_for(service)]
    if require_config("coordination.scheduler.enabled"):
        jobs.append(scheduler_tick_for(service))
    jobs.append(OAuthRelayCleanup(OAuthRelayStore.from_config(service.kb_manager)))
    jobs.append(
        DailyJob(
            "retention",
            service.space_lock.store,
            retention_run_time(),
            retention_job_for(service).run_once,
            clock=service.space_lock.now,
            interval_seconds=get_positive_int("coordination.scheduler.tick_seconds"),
        )
    )
    if require_config("proposals.enabled"):
        jobs.append(
            DailyJob(
                "hyperspace_proposals",
                service.space_lock.store,
                time.fromisoformat(str(require_config("proposals.run_after_utc"))),
                partial(run_scheduled, service),
                clock=service.space_lock.now,
                interval_seconds=get_positive_int("coordination.scheduler.tick_seconds"),
            )
        )
    return jobs
