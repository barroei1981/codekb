"""The replica job runner and the once-a-day claim."""

import asyncio
import logging
import threading
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from src.service.codekb_service import CodeKBService
from src.service.replica_jobs import ReplicaJobRunner, claim_daily

WAIT_SECONDS = 10


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


class CountingJob:
    def __init__(self, name: str, interval_seconds: int, failing_runs: int = 0) -> None:
        self.name = name
        self.interval_seconds = interval_seconds
        self.runs = 0
        self.ran = threading.Event()
        self._failing_runs = failing_runs

    def run_once(self) -> None:
        self.runs += 1
        self.ran.set()
        if self.runs <= self._failing_runs:
            raise RuntimeError("job broke")


@pytest.fixture
def store():
    return CodeKBService.instance().space_lock.store


def test_claim_daily_once_per_day(store):
    job_name = f"daily-{uuid4().hex}"
    first_day = date(2026, 3, 1)

    assert claim_daily(store, job_name, first_day) is True
    assert claim_daily(store, job_name, first_day) is False
    assert claim_daily(store, job_name, first_day + timedelta(days=1)) is True

    body, _ = store.read_json(f"jobs/{job_name}/2026-03-01.json")
    assert set(body) == {"replica_id", "claimed_at"}


@pytest.mark.anyio
async def test_a_job_runs_when_its_interval_has_passed_and_not_before():
    clock = FakeClock()
    job = CountingJob("tick", interval_seconds=60)
    runner = ReplicaJobRunner([job], clock=clock)

    await runner.run_due()
    clock.advance(59)
    await runner.run_due()
    assert job.runs == 0

    clock.advance(1)
    await runner.run_due()
    await runner.run_due()
    assert job.runs == 1

    clock.advance(60)
    await runner.run_due()
    assert job.runs == 2


@pytest.mark.anyio
async def test_job_exception_does_not_stop_runner(caplog):
    clock = FakeClock()
    failing = CountingJob("failing", interval_seconds=10, failing_runs=1)
    healthy = CountingJob("healthy", interval_seconds=10)
    runner = ReplicaJobRunner([failing, healthy], clock=clock)

    clock.advance(10)
    with caplog.at_level(logging.ERROR):
        await runner.run_due()
    clock.advance(10)
    await runner.run_due()

    assert (failing.runs, healthy.runs) == (2, 2)
    assert "replica_jobs.job_failed job=failing" in caplog.text


@pytest.mark.anyio
async def test_run_forever_runs_due_jobs_until_stopped():
    job = CountingJob("always-due", interval_seconds=0)
    runner = ReplicaJobRunner([job], clock=lambda: datetime.now(timezone.utc))

    task = asyncio.create_task(runner.run_forever())
    assert await asyncio.to_thread(job.ran.wait, WAIT_SECONDS)
    runner.stop()
    await asyncio.wait_for(task, WAIT_SECONDS)

    runs_at_stop = job.runs
    await asyncio.sleep(0)
    assert job.runs == runs_at_stop


@pytest.mark.anyio
async def test_runner_stops_on_shutdown_while_waiting_for_a_job():
    job = CountingJob("hourly", interval_seconds=3600)
    runner = ReplicaJobRunner([job], clock=lambda: datetime.now(timezone.utc))

    task = asyncio.create_task(runner.run_forever())
    runner.stop()
    await asyncio.wait_for(task, WAIT_SECONDS)

    assert job.runs == 0


@pytest.mark.anyio
async def test_runner_without_jobs_waits_only_for_the_stop():
    runner = ReplicaJobRunner([], clock=lambda: datetime.now(timezone.utc))

    task = asyncio.create_task(runner.run_forever())
    runner.stop()
    await asyncio.wait_for(task, WAIT_SECONDS)


class _NullAsyncContext:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *exc_info):
        return False


def _lifespan_patches(lifespan_module, jobs, marker):
    session_manager = MagicMock()
    session_manager.run = _NullAsyncContext
    return (
        patch.object(lifespan_module, "get_mcp_session_manager", lambda: session_manager),
        patch.object(lifespan_module, "sweep_source_cache_scratch", lambda: 0),
        patch.object(lifespan_module, "periodic_jobs", lambda service: jobs),
        patch.object(lifespan_module, "mark_runs_interrupted", marker),
    )


@pytest.mark.anyio
async def test_the_lifespan_runs_the_jobs_and_stops_them_before_marking_runs(caplog):
    from src.api import lifespan as lifespan_module

    job = CountingJob("always-due", interval_seconds=0)
    runs_when_marking: list[int] = []
    first, second, third, fourth = _lifespan_patches(
        lifespan_module, [job], lambda service: runs_when_marking.append(job.runs)
    )

    with first, second, third, fourth, caplog.at_level(logging.WARNING):
        async with lifespan_module.lifespan(MagicMock()):
            assert await asyncio.to_thread(job.ran.wait, WAIT_SECONDS)

    assert "replica_jobs.stop_timeout" not in caplog.text
    assert len(runs_when_marking) == 1
    assert job.runs == runs_when_marking[0]


@pytest.mark.anyio
async def test_the_lifespan_starts_no_runner_without_jobs():
    from src.api import lifespan as lifespan_module

    first, second, third, fourth = _lifespan_patches(lifespan_module, [], lambda service: 0)

    with first, second, third, fourth, patch.object(lifespan_module, "ReplicaJobRunner") as runner:
        async with lifespan_module.lifespan(MagicMock()):
            pass

    runner.assert_not_called()
