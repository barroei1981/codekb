"""Runs of a replica that is going away: the shutdown marking and the status freeze."""

import logging
import threading
from unittest.mock import MagicMock, patch

import pytest

from src.analysis.errors import LockLost
from src.core import config
from src.service.codekb_service import CodeKBService
from src.service.errors import SpaceLockUnavailableError
from src.service.run_recovery import ShutdownMarker, mark_runs_interrupted
from src.service.space_lock import SpaceLock, lease_marker_key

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

    def blocked_peek(space_id):
        release_marking.wait(timeout=10)
        return real_peek(space_id)

    try:
        with patch.object(lock, "peek", blocked_peek), caplog.at_level(logging.ERROR):
            assert mark(service, lock, deadline_seconds=0.1) == 0
    finally:
        release_marking.set()

    assert "shutdown.mark.deadline_exceeded unfinished=1" in caplog.text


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
