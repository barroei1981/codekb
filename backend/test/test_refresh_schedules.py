"""Scheduled refreshes: the schedule API, the slots a tick claims, and what a skipped slot records."""

import json
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.app import authz_exception_handler
from src.api.gates import gate_read, gate_write
from src.api.routes import analysis, schedules
from src.authz.errors import AuthzError, WriteDenied
from src.core.config import ConfigurationManager
from src.service.errors import PipelineCapacityError, ServiceError
from src.service.refresh_schedules import (
    INDEX_PREFIX,
    RefreshSchedule,
    SchedulerTick,
    index_key,
)
from src.service.replica_jobs import periodic_jobs
from test import refresh_characterization_support as support
from test.audit_support import entries_for, wait_for_entries
from test.refresh_characterization_support import (
    GIT_URL,
    create_space_at,
    read_status,
    TREE_V1,
    wait_for_ready,
    write_status,
)

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)

MONDAY_AT_TWO = datetime(2026, 3, 2, 2, 0, 30, tzinfo=timezone.utc)
SLOT = "20260302T0200Z"


class FakeClock:
    def __init__(self, now: datetime = MONDAY_AT_TWO) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(autouse=True)
def empty_schedule_index(service):
    """A tick reads every schedule in the shared bucket, so each test starts from none."""
    store = service.space_lock.store
    for key in store.list_keys(INDEX_PREFIX):
        store.delete(key)


@pytest.fixture
def space_id() -> str:
    return f"sched-{uuid4().hex[:12]}"


def seed_space(service, space_id: str, **changes) -> None:
    write_status(
        service,
        space_id,
        {
            "space_id": space_id,
            "status": "READY",
            "git_url": GIT_URL,
            "branch": "main",
            "git_commit_hash": "prior",
            **changes,
        },
    )


def schedule_space(service, space_id: str, *, frequency="daily", time_utc="02:00", weekday=None):
    schedule = RefreshSchedule(
        frequency, time_utc, weekday, "owner@example.com", "2026-01-01T00:00:00+00:00"
    )
    service.schedules.set(space_id, schedule, "owner-sub")
    return schedule


def tick_of(service, clock, replica_id="replica-a", **overrides) -> SchedulerTick:
    settings = {"interval_seconds": 60, "catch_up_seconds": 300, "slot_retention_days": 7}
    return SchedulerTick(service, clock=clock, replica_id=replica_id, **{**settings, **overrides})


def read_slot(service, space_id: str, slot: str = SLOT):
    stored = service.space_lock.store.read_json(f"spaces/{space_id}/schedule-slots/{slot}.json")
    return stored[0] if stored else None


class CountingRefresh:
    def __init__(self, outcome=None) -> None:
        self.calls: list[tuple] = []
        self._outcome = outcome
        self._guard = threading.Lock()

    def __call__(self, space_id, actor=None, actor_sub=None):
        with self._guard:
            self.calls.append((space_id, actor, actor_sub))
        if self._outcome is not None:
            raise self._outcome
        return {"space_id": space_id, "status": "SUBMITTED"}


def test_a_daily_schedule_is_due_once_a_day_inside_the_window():
    schedule = RefreshSchedule("daily", "02:00", None, None, "t")
    start = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)

    slots = schedule.due_slots(start, start + timedelta(days=2))

    assert slots == [
        datetime(2026, 3, 2, 2, 0, tzinfo=timezone.utc),
        datetime(2026, 3, 3, 2, 0, tzinfo=timezone.utc),
    ]
    assert schedule.due_slots(slots[0], slots[0]) == []


def test_a_weekly_schedule_is_due_on_its_weekday_only():
    wednesday = RefreshSchedule("weekly", "23:59", 2, None, "t")
    window_start = datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc)

    slots = wednesday.due_slots(window_start, window_start + timedelta(days=14))

    assert slots == [
        datetime(2026, 3, 4, 23, 59, tzinfo=timezone.utc),
        datetime(2026, 3, 11, 23, 59, tzinfo=timezone.utc),
    ]


def test_daily_slot_starts_one_refresh_across_two_ticks(service, clock, space_id):
    seed_space(service, space_id)
    schedule_space(service, space_id)
    refresh = CountingRefresh()
    ticks = [tick_of(service, clock, "replica-a"), tick_of(service, clock, "replica-b")]

    with patch.object(service, "refresh_space", refresh):
        for tick in ticks:
            tick.run_once()

    assert refresh.calls == [(space_id, "scheduler", "owner-sub")]
    slot = read_slot(service, space_id)
    assert (slot["state"], slot["reason"], slot["replica_id"]) == ("started", None, "replica-a")
    assert slot["schema_version"] == 1


def test_two_ticks_at_the_same_moment_start_one_refresh(service, clock, space_id):
    seed_space(service, space_id)
    schedule_space(service, space_id)
    refresh = CountingRefresh()
    both_ready = threading.Barrier(2)

    def tick(replica_id: str) -> None:
        both_ready.wait(timeout=10)
        tick_of(service, clock, replica_id).run_once()

    with patch.object(service, "refresh_space", refresh):
        threads = [
            threading.Thread(target=tick, args=(name,)) for name in ("replica-a", "replica-b")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            assert not thread.is_alive()

    assert len(refresh.calls) == 1


def test_a_slot_is_not_started_again_by_a_later_tick(service, clock, space_id):
    seed_space(service, space_id)
    schedule_space(service, space_id)
    refresh = CountingRefresh()
    tick = tick_of(service, clock)

    with patch.object(service, "refresh_space", refresh):
        tick.run_once()
        clock.advance(60)
        tick.run_once()

    assert len(refresh.calls) == 1


def test_busy_space_slot_recorded_skipped(service, clock, space_id):
    seed_space(service, space_id)
    schedule_space(service, space_id)
    holder = service.space_lock.acquire(space_id, "analysis")

    tick_of(service, clock).run_once()

    assert read_slot(service, space_id)["state"] == "skipped"
    assert read_slot(service, space_id)["reason"] == "space_busy"
    service.space_lock.release(holder)
    entries = wait_for_entries(
        service.kb_manager.s3_client,
        space_id,
        lambda found: any(
            e["action"] == "space.refresh" and e["outcome"] == "denied" for e in found
        ),
    )
    assert any(e["detail"] == {"reason": "space_busy", "operation": "analysis"} for e in entries)


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        (PipelineCapacityError(limit=1, retry_after=1), "capacity"),
        (ServiceError("Space 'x' is not ready (status: FAILED).", status_code=409), "not_ready"),
        (ServiceError("Space 'x' is busy (status: ANALYZING).", status_code=409), "space_busy"),
    ],
)
def test_a_refresh_that_cannot_start_is_recorded_skipped_with_its_reason(
    service, clock, space_id, outcome, reason
):
    seed_space(service, space_id)
    schedule_space(service, space_id)

    with patch.object(service, "refresh_space", CountingRefresh(outcome)):
        tick_of(service, clock).run_once()

    slot = read_slot(service, space_id)
    assert (slot["state"], slot["reason"]) == ("skipped", reason)


def test_removed_schedule_starts_nothing(service, clock, space_id):
    seed_space(service, space_id)
    schedule_space(service, space_id)
    service.schedules.remove(space_id)
    refresh = CountingRefresh()

    with patch.object(service, "refresh_space", refresh):
        tick_of(service, clock).run_once()

    assert refresh.calls == []
    assert read_slot(service, space_id) is None


def test_a_schedule_removed_between_the_listing_and_the_claim_starts_nothing(
    service, clock, space_id
):
    seed_space(service, space_id)
    schedule_space(service, space_id)
    status = read_status(service, space_id)
    del status["refresh_schedule"]
    write_status(service, space_id, status)
    refresh = CountingRefresh()

    with patch.object(service, "refresh_space", refresh):
        tick_of(service, clock).run_once()

    assert refresh.calls == []
    assert read_slot(service, space_id) is None


def test_missed_slot_beyond_catch_up_not_run(service, clock, space_id):
    seed_space(service, space_id)
    schedule_space(service, space_id)
    clock.now = datetime(2026, 3, 2, 2, 5, 1, tzinfo=timezone.utc)
    refresh = CountingRefresh()

    with patch.object(service, "refresh_space", refresh):
        tick_of(service, clock).run_once()
        assert refresh.calls == []
        clock.now = datetime(2026, 3, 2, 2, 4, 59, tzinfo=timezone.utc)
        tick_of(service, clock).run_once()

    assert len(refresh.calls) == 1


def test_only_the_latest_missed_slot_is_run(service, clock, space_id):
    seed_space(service, space_id)
    schedule_space(service, space_id, frequency="daily", time_utc="02:00")
    clock.now = datetime(2026, 3, 2, 2, 0, 30, tzinfo=timezone.utc)
    refresh = CountingRefresh()

    with patch.object(service, "refresh_space", refresh):
        tick_of(service, clock, catch_up_seconds=3 * 86400).run_once()

    assert len(refresh.calls) == 1
    assert read_slot(service, space_id, SLOT) is not None
    assert read_slot(service, space_id, "20260301T0200Z") is None


def test_deleted_space_slot_cleaned_and_no_prefix_left(service, clock, space_id):
    seed_space(service, space_id)
    schedule_space(service, space_id)
    service.space_lock.store.delete(f"spaces/{space_id}/status.json")
    refresh = CountingRefresh()

    with patch.object(service, "refresh_space", refresh):
        tick_of(service, clock).run_once()

    assert refresh.calls == []
    assert service.space_lock.store.list_keys(f"spaces/{space_id}/") == []
    assert service.space_lock.store.read_json(index_key(space_id)) is None


def test_old_slots_cleaned(service, clock, space_id):
    seed_space(service, space_id)
    schedule_space(service, space_id)
    store = service.space_lock.store
    prefix = f"spaces/{space_id}/schedule-slots/"
    store.put_json(f"{prefix}20260220T0200Z.json", {"state": "started"})
    store.put_json(f"{prefix}20260226T0200Z.json", {"state": "started"})

    with patch.object(service, "refresh_space", CountingRefresh()):
        tick_of(service, clock).run_once()

    assert store.list_keys(prefix) == [f"{prefix}20260226T0200Z.json", f"{prefix}{SLOT}.json"]


def test_one_failing_space_does_not_stop_the_tick(service, clock, caplog):
    broken, healthy = f"sched-{uuid4().hex[:8]}", f"sched-{uuid4().hex[:8]}"
    for space in (broken, healthy):
        seed_space(service, space)
        schedule_space(service, space)
    real_read_status = service._read_status

    def failing_for_broken(space_id):
        if space_id == broken:
            raise RuntimeError("status store down")
        return real_read_status(space_id)

    refresh = CountingRefresh()
    with (
        patch.object(service, "_read_status", failing_for_broken),
        patch.object(service, "refresh_space", refresh),
    ):
        tick_of(service, clock).run_once()

    assert [call[0] for call in refresh.calls] == [healthy]
    assert f"schedule.tick_failed space={broken}" in caplog.text


def test_the_scheduled_refresh_is_audited_as_the_scheduler(service, clock, space_id):
    seed_space(service, space_id)
    schedule_space(service, space_id)

    with patch.object(service, "refresh_space", CountingRefresh()):
        tick_of(service, clock).run_once()

    (entry,) = entries_for(service.kb_manager.s3_client, space_id)
    assert entry["actor"] == {"subject": "system:scheduler", "auth_mode": "system"}
    assert (entry["action"], entry["outcome"]) == ("space.refresh", "allowed")
    assert entry["detail"] == {"schedule_set_by": "owner@example.com"}


def test_a_scheduled_refresh_runs_to_ready_and_keeps_the_schedule(
    service, clock, git_remote, monkeypatch
):
    monkeypatch.setattr("src.service.space_runs.build_git_env", lambda url, sub: {})
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    schedule_space(service, space_id)

    tick_of(service, clock).run_once()
    status = wait_for_ready(service, space_id)

    assert status["refresh_schedule"]["frequency"] == "daily"
    assert read_slot(service, space_id)["state"] == "started"
    entries = wait_for_entries(
        service.kb_manager.s3_client,
        space_id,
        lambda found: (
            [e["outcome"] for e in found if e["action"] == "space.refresh"]
            == ["allowed", "succeeded"]
        ),
    )
    assert {e["actor"]["subject"] for e in entries if e["action"] == "space.refresh"} == {
        "system:scheduler"
    }
    assert read_status(service, space_id)["refresh_actor"] == "scheduler"


def build_app(*, gates_open: bool) -> FastAPI:
    app = FastAPI()
    app.include_router(schedules.router, prefix="/api/spaces")
    app.include_router(analysis.router, prefix="/api/spaces")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    if gates_open:
        app.dependency_overrides[gate_write] = lambda: None
        app.dependency_overrides[gate_read] = lambda: None
    return app


@pytest.fixture
def client(service):
    with patch.object(auth_mod, "_REQUIRE_AUTH", False):
        with TestClient(build_app(gates_open=True), raise_server_exceptions=False) as test_client:
            yield test_client


@pytest.fixture
def gated_client(service):
    with (
        patch.object(auth_mod, "_REQUIRE_AUTH", False),
        patch("src.api.gates.require_authorization", return_value=True),
    ):
        with TestClient(build_app(gates_open=False), raise_server_exceptions=False) as test_client:
            yield test_client


def put_schedule(client, space_id, **body):
    return client.put(f"/api/spaces/{space_id}/schedule", json=body)


def test_put_sets_the_schedule_in_the_status_and_the_index(service, client, space_id):
    seed_space(service, space_id)

    response = put_schedule(client, space_id, frequency="weekly", time_utc="13:45", weekday=2)

    assert response.status_code == 200
    body = response.json()
    assert body["space_id"] == space_id
    schedule = body["refresh_schedule"]
    assert (schedule["frequency"], schedule["time_utc"], schedule["weekday"]) == (
        "weekly",
        "13:45",
        2,
    )
    assert read_status(service, space_id)["refresh_schedule"] == schedule
    index, _ = service.space_lock.store.read_json(index_key(space_id))
    assert index["space_id"] == space_id and index["frequency"] == "weekly"
    assert index["weekday"] == 2 and index["schema_version"] == 1
    assert index["set_by_sub"] is not None
    assert "set_by" not in index
    assert service.space_lock.peek(space_id) is None


def test_the_status_response_shows_the_schedule(service, client, space_id):
    seed_space(service, space_id)
    put_schedule(client, space_id, frequency="daily", time_utc="00:00")

    status = client.get(f"/api/spaces/{space_id}/status").json()

    assert status["refresh_schedule"]["time_utc"] == "00:00"
    seed_space(service, f"{space_id}-b")
    assert client.get(f"/api/spaces/{space_id}-b/status").json()["refresh_schedule"] is None


def test_put_is_audited_allowed_then_succeeded(service, client, space_id):
    seed_space(service, space_id)

    put_schedule(client, space_id, frequency="daily", time_utc="02:00")

    entries = wait_for_entries(
        service.kb_manager.s3_client, space_id, lambda found: len(found) == 2
    )
    assert [(e["action"], e["outcome"]) for e in entries] == [
        ("space.schedule.set", "allowed"),
        ("space.schedule.set", "succeeded"),
    ]
    assert entries[0]["detail"] == {"frequency": "daily", "time_utc": "02:00", "weekday": None}


@pytest.mark.parametrize(
    "body",
    [
        {"frequency": "weekly", "time_utc": "02:00"},
        {"frequency": "daily", "time_utc": "02:00", "weekday": 1},
        {"frequency": "weekly", "time_utc": "02:00", "weekday": 7},
        {"frequency": "hourly", "time_utc": "02:00"},
        {"frequency": "daily", "time_utc": "24:00"},
        {"frequency": "daily", "time_utc": "2:00"},
    ],
)
def test_an_invalid_schedule_is_422_and_changes_nothing(service, client, space_id, body):
    seed_space(service, space_id)

    assert put_schedule(client, space_id, **body).status_code == 422

    assert "refresh_schedule" not in read_status(service, space_id)
    assert entries_for(service.kb_manager.s3_client, space_id) == []


def test_weekly_requires_weekday_422(service, client, space_id):
    seed_space(service, space_id)

    response = put_schedule(client, space_id, frequency="weekly", time_utc="02:00")

    assert response.status_code == 422


def test_upload_space_refused_400(service, client, space_id):
    write_status(service, space_id, {"space_id": space_id, "status": "READY"})

    response = put_schedule(client, space_id, frequency="daily", time_utc="02:00")

    assert response.status_code == 400
    assert response.json()["detail"] == "Scheduled refresh needs a Git-sourced space."
    assert service.space_lock.store.read_json(index_key(space_id)) is None


def test_unknown_space_is_404(client, space_id):
    assert put_schedule(client, space_id, frequency="daily", time_utc="02:00").status_code == 404


def test_a_busy_space_is_409_space_busy(service, client, space_id):
    seed_space(service, space_id)
    holder = service.space_lock.acquire(space_id, "analysis")

    response = put_schedule(client, space_id, frequency="daily", time_utc="02:00")

    assert response.status_code == 409
    assert response.json()["reason"] == "space_busy"
    assert "refresh_schedule" not in read_status(service, space_id)
    service.space_lock.release(holder)


def test_read_only_user_403(service, gated_client, space_id):
    seed_space(service, space_id)

    with (
        patch("src.api.gates.current_auth_context"),
        patch("src.api.gates.repo_access.can_write", side_effect=WriteDenied()),
    ):
        put = put_schedule(gated_client, space_id, frequency="daily", time_utc="02:00")
        delete = gated_client.delete(f"/api/spaces/{space_id}/schedule")

    assert (put.status_code, delete.status_code) == (403, 403)
    assert "refresh_schedule" not in read_status(service, space_id)
    entries = entries_for(service.kb_manager.s3_client, space_id)
    assert [(e["action"], e["outcome"]) for e in entries] == [
        ("space.schedule.set", "denied"),
        ("space.schedule.remove", "denied"),
    ]


def test_delete_removes_the_schedule_and_is_idempotent(service, client, space_id):
    seed_space(service, space_id)
    put_schedule(client, space_id, frequency="daily", time_utc="02:00")

    first = client.delete(f"/api/spaces/{space_id}/schedule")
    second = client.delete(f"/api/spaces/{space_id}/schedule")

    assert (first.status_code, second.status_code) == (204, 204)
    assert "refresh_schedule" not in read_status(service, space_id)
    assert service.space_lock.store.read_json(index_key(space_id)) is None
    entries = wait_for_entries(
        service.kb_manager.s3_client,
        space_id,
        lambda found: [e["action"] for e in found].count("space.schedule.remove") == 4,
    )
    assert entries


def test_a_schedule_survives_a_status_write_by_another_writer(service, space_id):
    seed_space(service, space_id)
    real_read = service._read_status_with_etag
    interfered = []

    def read_then_interfere(requested):
        status, etag = real_read(requested)
        if not interfered:
            interfered.append(True)
            write_status(service, requested, {**status, "note": "written meanwhile"})
        return status, etag

    with patch.object(service, "_read_status_with_etag", read_then_interfere):
        schedule_space(service, space_id)

    stored = read_status(service, space_id)
    assert stored["note"] == "written meanwhile"
    assert stored["refresh_schedule"]["time_utc"] == "02:00"


def test_the_scheduler_job_is_registered_when_enabled(service):
    names = [job.name for job in periodic_jobs(service)]
    with patch("src.service.replica_jobs.require_config", return_value=False):
        names_when_disabled = [job.name for job in periodic_jobs(service)]

    assert names == [
        "lease_sweeper",
        "schedule",
        "oauth_relay_cleanup",
        "retention",
        "hyperspace_proposals",
    ]
    assert names_when_disabled == ["lease_sweeper", "oauth_relay_cleanup", "retention"]
    assert [job.interval_seconds for job in periodic_jobs(service)] == [60, 60, 3600, 60, 60]


def test_the_scheduler_settings_have_environment_overrides(monkeypatch):
    monkeypatch.setenv("CODEKB_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("CODEKB_SCHEDULER_TICK_SECONDS", "30")
    monkeypatch.setenv("CODEKB_SCHEDULER_CATCH_UP_SECONDS", "120")
    monkeypatch.setenv("CODEKB_SCHEDULER_SLOT_RETENTION_DAYS", "3")
    manager = ConfigurationManager()
    manager.load_configuration()

    assert manager.get_config_value("coordination.scheduler.enabled") is False
    assert [
        int(manager.get_config_value(f"coordination.scheduler.{name}"))
        for name in ("tick_seconds", "catch_up_seconds", "slot_retention_days")
    ] == [30, 120, 3]


def test_the_index_entry_holds_no_identity_but_the_subject(service, space_id):
    seed_space(service, space_id)
    schedule_space(service, space_id)

    body, _ = service.space_lock.store.read_json(index_key(space_id))

    assert set(body) == {
        "schema_version",
        "space_id",
        "frequency",
        "time_utc",
        "weekday",
        "set_by_sub",
        "updated_at",
    }
    assert "owner@example.com" not in json.dumps(body)
