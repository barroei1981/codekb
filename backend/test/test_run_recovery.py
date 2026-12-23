"""Runs of a replica that is going away: the shutdown marking and the status freeze."""

import logging
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from src.analysis.errors import LockLost
from src.core import config
from src.core.config import ConfigurationManager
from src.service.codekb_service import CodeKBService
from src.service.errors import SpaceLockUnavailableError
from src.service.replica_jobs import periodic_jobs
from src.service.run_recovery import (
    LeaseSweeper,
    ShutdownMarker,
    lease_sweeper_for,
    mark_runs_interrupted,
)
from src.service.space_lock import LEASE_MARKER_PREFIX, SpaceLock, lease_marker_key
from test.conftest import BACKGROUND_THREAD_PREFIXES

SPACE_IDS = [*(f"a{index}" for index in range(10)), "r1", "s1", "o1", "m1", "fresh"]
RUNNING_REFRESH_STEPS = [{"step": "parse_changed", "status": "in_progress"}]


@pytest.fixture
def service() -> CodeKBService:
    return CodeKBService.instance()


@pytest.fixture
def lock(service) -> SpaceLock:
    return service.space_lock


@pytest.fixture(autouse=True)
def empty_bucket(service):
    """The moto bucket outlives a test, and these tests list what a run leaves in it."""
    store = service.space_lock.store
    for space_id in SPACE_IDS:
        for key in [*store.list_keys(f"spaces/{space_id}/"), lease_marker_key(space_id)]:
            store.delete(key)


def seed_refresh(service, space_id: str) -> None:
    service._write_status(
        space_id,
        {
            "space_id": space_id,
            "status": "REFRESHING",
            "current_step": "parse_changed",
            "git_url": "https://example.com/r.git",
            "git_commit_hash": "prior",
            "refresh_pipeline_runs": [
                {"started_at": "t", "steps": [dict(RUNNING_REFRESH_STEPS[0])]}
            ],
        },
    )


def seed_analysis(service, space_id: str, status: str = "ANALYZING") -> None:
    service._write_status(space_id, {"space_id": space_id, "status": status, "git_url": "u"})


def hold(service, lock, space_id: str, operation: str, *, checkpoint: bool):
    lease = lock.acquire(space_id, operation)
    if checkpoint:
        lock.mark_checkpoint(lease)
    return lease


def mark(service, lock, deadline_seconds: float = 5) -> int:
    return ShutdownMarker(lock, service.status_store, deadline_seconds=deadline_seconds).mark_all()


def test_shutdown_marks_refresh_failed_with_reason_shutdown(service, lock):
    seed_refresh(service, "r1")
    hold(service, lock, "r1", "refresh", checkpoint=False)

    assert mark(service, lock) == 1

    status = service._read_status("r1")
    assert status["status"] == "REFRESH_FAILED"
    assert status["failure_reason"] == "shutdown"
    assert status["error"] == "[refresh] parse_changed: interrupted by container shutdown"
    assert "resume_pending" not in status
    assert status["git_commit_hash"] == "prior"
    assert status["refresh_pipeline_runs"][-1]["steps"][0]["status"] == "failed"


def test_shutdown_marks_analysis_failed_with_reason_shutdown(service, lock):
    seed_analysis(service, "a1", "SUMMARIZING")
    hold(service, lock, "a1", "analysis", checkpoint=False)

    mark(service, lock)

    status = service._read_status("a1")
    assert status["status"] == "FAILED"
    assert status["failure_reason"] == "shutdown"
    assert status["error"] == "Analysis interrupted by container shutdown. Please retry."


def test_shutdown_releases_lock(service, lock):
    seed_analysis(service, "a1")
    hold(service, lock, "a1", "analysis", checkpoint=False)

    mark(service, lock)

    assert lock.peek("a1") is None
    assert lock.store.read_json(lease_marker_key("a1")) is None


def test_shutdown_hands_over_checkpointed_refresh(service, lock):
    seed_refresh(service, "r1")
    lease = hold(service, lock, "r1", "refresh", checkpoint=True)

    mark(service, lock)

    status = service._read_status("r1")
    assert (status["status"], status["failure_reason"]) == ("REFRESH_FAILED", "shutdown")
    assert status["resume_pending"] is True
    handed_over = lock.peek("r1")
    assert handed_over.run_id == lease.record.run_id
    assert handed_over.checkpoint is True
    assert handed_over.is_expired(lock._clock())
    assert lock.store.read_json(lease_marker_key("r1")) is not None


def test_shutdown_hands_over_checkpointed_first_analysis(service, lock):
    seed_analysis(service, "a1")
    hold(service, lock, "a1", "upload_analysis", checkpoint=True)

    mark(service, lock)

    status = service._read_status("a1")
    assert status["status"] == "FAILED"
    assert status["failure_reason"] == "shutdown"
    assert status["resume_pending"] is True
    assert (
        status["error"] == "Analysis interrupted by container shutdown. It resumes automatically."
    )
    record = lock.peek("a1")
    assert record.checkpoint is True and record.is_expired(lock._clock())


def test_shutdown_marks_uncheckpointed_analysis_failed_and_releases(service, lock):
    seed_analysis(service, "a1")
    hold(service, lock, "a1", "analysis", checkpoint=False)

    mark(service, lock)

    assert "resume_pending" not in service._read_status("a1")
    assert lock.peek("a1") is None


@pytest.mark.parametrize(
    ("operation", "setting"),
    [("refresh", "refresh.resume.enabled"), ("analysis", "analysis.resume.enabled")],
)
def test_resume_disabled_keeps_the_plain_marking(service, lock, monkeypatch, operation, setting):
    seed_refresh(service, "s1") if operation == "refresh" else seed_analysis(service, "s1")
    hold(service, lock, "s1", operation, checkpoint=True)
    real_require_config = config.require_config
    monkeypatch.setattr(
        "src.service.run_recovery.require_config",
        lambda key, *rest: False if key == setting else real_require_config(key, *rest),
    )

    mark(service, lock)

    assert "resume_pending" not in service._read_status("s1")
    assert lock.peek("s1") is None


def test_a_space_not_marked_running_keeps_its_status(service, lock):
    service._write_status("a1", {"space_id": "a1", "status": "READY"})
    hold(service, lock, "a1", "analysis", checkpoint=False)

    mark(service, lock)

    assert service._read_status("a1") == {"space_id": "a1", "status": "READY"}
    assert lock.peek("a1") is None


def test_only_runs_are_marked_not_other_operations(service, lock):
    service._write_status("o1", {"space_id": "o1", "status": "READY"})
    hold(service, lock, "o1", "overview", checkpoint=False)

    assert mark(service, lock) == 0
    assert lock.peek("o1") is not None


def test_status_write_after_shutdown_is_frozen(service, lock):
    seed_analysis(service, "a1")
    hold(service, lock, "a1", "analysis", checkpoint=True)
    mark(service, lock)
    marked = service._read_status("a1")

    with pytest.raises(LockLost):
        service._write_status("a1", {**marked, "status": "ANALYZING", "current_step": "analyze"})

    assert service._read_status("a1") == marked


def test_a_handed_over_lock_is_not_renewed_or_released_by_its_own_run(service, lock):
    seed_refresh(service, "r1")
    lease = hold(service, lock, "r1", "refresh", checkpoint=True)
    mark(service, lock)
    expires_at = lock.peek("r1").expires_at

    with pytest.raises(LockLost):
        lock.renew(lease)
    assert lock.release(lease) is False

    assert lock.peek("r1").expires_at == expires_at


def test_a_new_acquire_is_refused_after_shutdown_starts(service, lock):
    mark(service, lock)

    with pytest.raises(SpaceLockUnavailableError):
        lock.acquire("fresh", "analysis")
    assert lock.take_over_expired("fresh", "analysis", "run") is None


def test_shutdown_marks_ten_runs_within_deadline(service, lock):
    for index in range(10):
        seed_analysis(service, f"a{index}")
        hold(service, lock, f"a{index}", "analysis", checkpoint=index % 2 == 0)

    assert mark(service, lock, deadline_seconds=2) == 10

    for index in range(10):
        status = service._read_status(f"a{index}")
        assert status["failure_reason"] == "shutdown"
        assert status.get("resume_pending", False) == (index % 2 == 0)


def test_runs_unfinished_at_the_deadline_are_logged_and_left_to_the_sweeper(service, lock, caplog):
    seed_analysis(service, "a1")
    hold(service, lock, "a1", "analysis", checkpoint=False)
    release_marking = threading.Event()
    real_peek = lock.peek
    marking_threads: list[str] = []

    def blocked_peek(space_id):
        marking_threads.append(threading.current_thread().name)
        release_marking.wait(timeout=10)
        return real_peek(space_id)

    try:
        with patch.object(lock, "peek", blocked_peek), caplog.at_level(logging.ERROR):
            assert mark(service, lock, deadline_seconds=0.1) == 0
    finally:
        release_marking.set()

    assert "shutdown.mark.deadline_exceeded unfinished=1" in caplog.text
    # The name conftest joins: this thread is still writing when the test returns.
    assert marking_threads[0].startswith(BACKGROUND_THREAD_PREFIXES)


def test_a_failing_store_does_not_raise_from_marking(service, lock, caplog):
    seed_analysis(service, "a1")
    hold(service, lock, "a1", "analysis", checkpoint=False)

    with patch.object(lock, "peek", side_effect=RuntimeError("store down")):
        assert mark(service, lock) == 0

    assert "shutdown.mark.run_failed space=a1" in caplog.text


def test_lease_marker_is_written_renewed_and_deleted(service, lock):
    lease = lock.acquire("m1", "refresh")
    marker_key = lease_marker_key("m1")
    body, _ = lock.store.read_json(marker_key)
    assert body["space_id"] == "m1" and body["run_id"] == lease.record.run_id
    assert body["operation"] == "refresh" and body["schema_version"] == 1

    renewed = lock.renew(lease)
    assert (
        lock.store.read_json(marker_key)[0]["expires_at"] == renewed.record.expires_at.isoformat()
    )

    lock.release(renewed)
    assert lock.store.read_json(marker_key) is None


def test_the_marker_lives_outside_the_spaces_prefix(service, lock):
    lock.acquire("m1", "refresh")
    assert lease_marker_key("m1").startswith("run-leases/")
    assert lock.store.list_keys("spaces/m1/") == ["spaces/m1/lock.json"]


def test_a_service_that_never_built_its_lock_marks_nothing():
    service = MagicMock()
    service.__dict__.pop("space_lock", None)
    assert mark_runs_interrupted(service) == 0


@pytest.mark.anyio
async def test_the_lifespan_marks_the_runs_after_the_mcp_manager_stops(service, lock):
    from src.api import lifespan as lifespan_module

    seed_analysis(service, "a1")
    hold(service, lock, "a1", "analysis", checkpoint=True)
    session_manager = MagicMock()
    events: list[str] = []

    class SessionContext:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *exc_info):
            events.append("mcp stopped")
            assert service._read_status("a1")["status"] == "ANALYZING"
            return False

    session_manager.run = SessionContext
    with (
        patch.object(lifespan_module, "get_mcp_session_manager", lambda: session_manager),
        patch.object(lifespan_module, "sweep_source_cache_scratch", lambda: 0),
    ):
        async with lifespan_module.lifespan(MagicMock()):
            pass

    assert service._read_status("a1")["resume_pending"] is True
    assert events == ["mcp stopped"]


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime.now(timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def lock_on(store, clock: FakeClock) -> SpaceLock:
    return SpaceLock(store, lease_seconds=120, renew_seconds=30, stop_poll_seconds=0, clock=clock)


@pytest.fixture
def fake_lock(service, clock) -> SpaceLock:
    """The service's lock, judging leases by the fake clock."""
    service.space_lock = lock_on(service.space_lock.store, clock)
    return service.space_lock


@pytest.fixture(autouse=True)
def empty_lease_markers(service):
    """A sweep examines every marker in the shared bucket, so it starts from none."""
    store = service.space_lock.store
    for key in store.list_keys(LEASE_MARKER_PREFIX):
        store.delete(key)


def sweeper_of(service, lock, clock, resume=None) -> LeaseSweeper:
    return LeaseSweeper(lock, service.status_store, resume, clock=clock, interval_seconds=60)


def expire(lock, clock: FakeClock) -> None:
    clock.advance(lock.lease_seconds + 1)


@pytest.mark.parametrize("operation", ["refresh", "analysis", "upload_analysis"])
def test_sweeper_marks_expired_lease_failed(service, fake_lock, clock, operation):
    seed_refresh(service, "s1") if operation == "refresh" else seed_analysis(service, "s1")
    hold(service, fake_lock, "s1", operation, checkpoint=False)
    expire(fake_lock, clock)
    resume = MagicMock()

    report = sweeper_of(service, fake_lock, clock, resume).sweep_once()

    assert (report.examined, report.marked_failed, report.resumed, report.skipped_live) == (
        1,
        1,
        0,
        0,
    )
    status = service._read_status("s1")
    assert status["status"] == ("REFRESH_FAILED" if operation == "refresh" else "FAILED")
    assert status["failure_reason"] == "lease_expired"
    assert "the container running it stopped (lease expired at " in status["error"]
    assert "resume_pending" not in status
    assert fake_lock.peek("s1") is None
    assert fake_lock.store.read_json(lease_marker_key("s1")) is None
    resume.assert_not_called()


def test_sweeper_skips_live_lease(service, fake_lock, clock):
    seed_analysis(service, "a1")
    lease = hold(service, fake_lock, "a1", "analysis", checkpoint=True)
    clock.advance(fake_lock.lease_seconds - 1)

    report = sweeper_of(service, fake_lock, clock, MagicMock()).sweep_once()

    assert (report.examined, report.skipped_live, report.marked_failed) == (1, 1, 0)
    assert service._read_status("a1")["status"] == "ANALYZING"
    assert fake_lock.peek("a1").run_id == lease.record.run_id


def test_sweeper_deletes_orphan_marker(service, fake_lock, clock):
    fake_lock.store.put_json(lease_marker_key("a1"), {"space_id": "a1"})

    report = sweeper_of(service, fake_lock, clock).sweep_once()

    assert report.examined == 1 and report.marked_failed == 0
    assert fake_lock.store.read_json(lease_marker_key("a1")) is None


def test_sweeper_ends_the_lock_of_an_operation_that_is_not_a_run(service, fake_lock, clock):
    service._write_status("o1", {"space_id": "o1", "status": "READY"})
    hold(service, fake_lock, "o1", "overview", checkpoint=False)
    expire(fake_lock, clock)

    sweeper_of(service, fake_lock, clock).sweep_once()

    assert fake_lock.peek("o1") is None
    assert service._read_status("o1") == {"space_id": "o1", "status": "READY"}


def run_two_sweepers_at_once(service, clock, resume) -> list:
    store = service.space_lock.store
    sweepers = [sweeper_of(service, lock_on(store, clock), clock, resume) for _ in range(2)]
    both_ready = threading.Barrier(2)
    reports = []

    def sweep(sweeper) -> None:
        both_ready.wait(timeout=10)
        reports.append(sweeper.sweep_once())

    threads = [threading.Thread(target=sweep, args=(sweeper,)) for sweeper in sweepers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
        assert not thread.is_alive()
    return reports


def test_two_sweepers_one_marks(service, fake_lock, clock):
    seed_analysis(service, "a1")
    hold(service, fake_lock, "a1", "analysis", checkpoint=False)
    expire(fake_lock, clock)

    reports = run_two_sweepers_at_once(service, clock, resume=None)

    assert sum(report.marked_failed for report in reports) == 1
    assert service._read_status("a1")["failure_reason"] == "lease_expired"


def test_two_sweepers_one_resumes(service, fake_lock, clock):
    seed_analysis(service, "a1")
    hold(service, fake_lock, "a1", "analysis", checkpoint=True)
    expire(fake_lock, clock)
    resumed: list[str] = []

    reports = run_two_sweepers_at_once(
        service, clock, resume=lambda space_id, lease: resumed.append(space_id)
    )

    assert sum(report.resumed for report in reports) == 1
    assert resumed == ["a1"]


@pytest.mark.parametrize("operation", ["refresh", "analysis", "upload_analysis"])
def test_sweeper_hands_a_checkpointed_run_to_resume(service, fake_lock, clock, operation):
    seed_refresh(service, "s1") if operation == "refresh" else seed_analysis(service, "s1")
    dead = hold(service, fake_lock, "s1", operation, checkpoint=True)
    expire(fake_lock, clock)
    handed: list[tuple[str, object]] = []

    report = sweeper_of(
        service, fake_lock, clock, lambda space_id, lease: handed.append((space_id, lease))
    ).sweep_once()

    assert (report.resumed, report.marked_failed) == (1, 0)
    [(space_id, lease)] = handed
    assert space_id == "s1"
    assert lease.record.operation == operation
    assert lease.record.run_id == dead.record.run_id
    assert lease.record.stop_requested is False
    assert fake_lock.peek("s1").run_id == lease.record.run_id
    assert service._read_status("s1")["status"] in ("REFRESHING", "ANALYZING")


def test_sweeper_without_a_resume_marks_a_checkpointed_run_failed(service, fake_lock, clock):
    seed_analysis(service, "a1")
    hold(service, fake_lock, "a1", "analysis", checkpoint=True)
    expire(fake_lock, clock)

    report = sweeper_of(service, fake_lock, clock, resume=None).sweep_once()

    assert report.marked_failed == 1
    assert service._read_status("a1")["failure_reason"] == "lease_expired"


def test_a_stop_asked_for_while_the_run_waits_for_its_resume_reaches_the_resumer(
    service, fake_lock, clock
):
    seed_analysis(service, "a1")
    hold(service, fake_lock, "a1", "analysis", checkpoint=True)
    expire(fake_lock, clock)
    assert fake_lock.request_stop("a1") == "analysis"
    handed = []

    sweeper_of(service, fake_lock, clock, lambda _, lease: handed.append(lease)).sweep_once()

    assert handed[0].record.stop_requested is True
    assert fake_lock.peek("a1").stop_requested is True


def test_a_stop_cannot_be_asked_for_an_expired_run_without_a_checkpoint(service, fake_lock, clock):
    seed_analysis(service, "a1")
    hold(service, fake_lock, "a1", "analysis", checkpoint=False)
    expire(fake_lock, clock)

    assert fake_lock.request_stop("a1") is None
    assert fake_lock.peek("a1").stop_requested is False


def test_a_take_over_drops_the_stop_of_the_dead_run_unless_it_is_to_be_resumed(
    service, fake_lock, clock
):
    seed_analysis(service, "a1")
    hold(service, fake_lock, "a1", "analysis", checkpoint=True)
    fake_lock.request_stop("a1")
    expire(fake_lock, clock)

    taken = fake_lock.take_over_expired("a1", "analysis", "new-run")

    assert taken.record.stop_requested is False


def test_one_failing_space_does_not_stop_the_sweep(service, fake_lock, clock, caplog):
    for space_id in ("a1", "a2"):
        seed_analysis(service, space_id)
        hold(service, fake_lock, space_id, "analysis", checkpoint=False)
    expire(fake_lock, clock)
    real_record = service.status_store.record_interrupted

    def failing_for_a1(space_id, *arguments, **keywords):
        if space_id == "a1":
            raise RuntimeError("status store down")
        return real_record(space_id, *arguments, **keywords)

    with (
        patch.object(service.status_store, "record_interrupted", failing_for_a1),
        caplog.at_level(logging.ERROR),
    ):
        report = sweeper_of(service, fake_lock, clock).sweep_once()

    assert (report.examined, report.marked_failed) == (2, 1)
    assert service._read_status("a2")["failure_reason"] == "lease_expired"
    assert "sweeper.space_failed space=a1" in caplog.text


def test_a_replica_that_is_shutting_down_takes_nothing_over(service, fake_lock, clock):
    seed_analysis(service, "a1")
    hold(service, fake_lock, "a1", "analysis", checkpoint=False)
    expire(fake_lock, clock)
    fake_lock.freeze_local_runs()

    report = sweeper_of(service, fake_lock, clock).sweep_once()

    assert report.marked_failed == 0
    assert service._read_status("a1")["status"] == "ANALYZING"


@pytest.mark.parametrize(
    ("operation", "resumer"),
    [
        ("refresh", "resume_refresh"),
        ("analysis", "resume_analysis"),
        ("upload_analysis", "resume_analysis"),
    ],
)
def test_the_service_sweeper_dispatches_a_checkpoint_to_the_resumer_of_its_kind(
    service, fake_lock, clock, operation, resumer
):
    seed_refresh(service, "s1") if operation == "refresh" else seed_analysis(service, "s1")
    hold(service, fake_lock, "s1", operation, checkpoint=True)
    expire(fake_lock, clock)

    with (
        patch.object(service.space_runs, "resume_refresh") as resume_refresh,
        patch.object(service.space_runs, "resume_analysis") as resume_analysis,
    ):
        lease_sweeper_for(service).sweep_once()

    called = {"resume_refresh": resume_refresh, "resume_analysis": resume_analysis}
    for name, mock in called.items():
        if name == resumer:
            mock.assert_called_once()
            assert mock.call_args.args[0] == "s1"
        else:
            mock.assert_not_called()


def test_the_sweeper_is_a_periodic_job_with_the_configured_interval(service):
    [job] = [job for job in periodic_jobs(service) if job.name == "lease_sweeper"]

    assert job.interval_seconds == 60


def test_the_settings_have_environment_overrides(monkeypatch):
    monkeypatch.setenv("CODEKB_SWEEPER_INTERVAL_SECONDS", "15")
    monkeypatch.setenv("CODEKB_SHUTDOWN_DEADLINE_SECONDS", "7")
    monkeypatch.setenv("CODEKB_REFRESH_RESUME_ENABLED", "false")
    manager = ConfigurationManager()
    manager.load_configuration()

    assert manager.get_config_value("coordination.sweeper.interval_seconds") == "15"
    assert manager.get_config_value("coordination.shutdown.deadline_seconds") == "7"
    assert manager.get_config_value("refresh.resume.enabled") is False


class _NullAsyncContext:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *exc_info):
        return False


@pytest.mark.anyio
async def test_startup_sweep_runs_before_first_request():
    from src.api import lifespan as lifespan_module

    events: list[str] = []
    session_manager = MagicMock()

    class SessionContext:
        async def __aenter__(self):
            events.append("serving")

        async def __aexit__(self, *exc_info):
            return False

    session_manager.run = SessionContext
    sweeper = MagicMock()
    sweeper.sweep_once.side_effect = lambda: events.append("sweep")
    with (
        patch.object(lifespan_module, "lease_sweeper_for", lambda service: sweeper),
        patch.object(lifespan_module, "get_mcp_session_manager", lambda: session_manager),
        patch.object(lifespan_module, "sweep_source_cache_scratch", lambda: 0),
    ):
        async with lifespan_module.lifespan(MagicMock()):
            pass

    assert events == ["sweep", "serving"]


@pytest.mark.anyio
async def test_a_failing_startup_sweep_does_not_stop_startup(caplog):
    from src.api import lifespan as lifespan_module

    session_manager = MagicMock()
    session_manager.run = _NullAsyncContext
    sweeper = MagicMock()
    sweeper.sweep_once.side_effect = RuntimeError("bucket unreachable")
    with (
        patch.object(lifespan_module, "lease_sweeper_for", lambda service: sweeper),
        patch.object(lifespan_module, "get_mcp_session_manager", lambda: session_manager),
        patch.object(lifespan_module, "sweep_source_cache_scratch", lambda: 0),
        caplog.at_level(logging.WARNING),
    ):
        async with lifespan_module.lifespan(MagicMock()):
            pass

    assert "Startup lease sweep failed" in caplog.text
