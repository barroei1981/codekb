"""Periodic jobs of one replica, and the claim that lets a daily job run once across replicas."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Protocol

from ..persistence.conditional_store import ConditionalObjectStore
from ..persistence.oauth_relay_store import OAuthRelayCleanup, OAuthRelayStore
from ..core.config import require_config
from .refresh_schedules import scheduler_tick_for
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


def periodic_jobs(service: "CodeKBService") -> list[PeriodicJob]:
    """The jobs this replica runs on a timer."""
    jobs: list[PeriodicJob] = [lease_sweeper_for(service)]
    if require_config("coordination.scheduler.enabled"):
        jobs.append(scheduler_tick_for(service))
    jobs.append(OAuthRelayCleanup(OAuthRelayStore.from_config(service.kb_manager)))
    return jobs
