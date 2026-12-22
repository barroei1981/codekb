"""Stopping a running refresh: the stop route, the safe points and the STOPPED ending.

The refresh cases run the orchestrator against a real local git repository and the in-memory
S3 and S3 Vectors fakes (the harness of the refresh characterization tests). A stop is either
injected at a named safe point or requested through the route while a refresh is held open
inside its summarization step.
"""

import contextlib
import threading
import time
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.analysis.errors import RunStopped
from src.analysis.refresh_orchestrator import RefreshOrchestrator
from src.api.app import authz_exception_handler
from src.api.gates import gate_read, gate_write
from src.api.routes import analysis, run_control, spaces
from src.authz.errors import AuthzError, WriteDenied
from src.persistence.conditional_store import ConditionalStoreError
from src.service.space_lock import RunControl
from src.vector.s3_vectors_client import S3VectorsClient
from test import refresh_characterization_support as support
from test.audit_support import entries_for, wait_for_entries
from test.refresh_characterization_support import (
    TREE_V1,
    TREE_V2_CHANGES,
    create_space_at,
    open_refresh_run,
    read_space_object,
    read_status,
    write_status,
)

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)

WAIT_SECONDS = 20.0
POLL_INTERVAL_SECONDS = 0.02
REFRESH_STEPS_BEFORE_COMMIT = (
    "clone",
    "remediate_depth",
    "refresh_diff",
    "language_set",
    "parse_changed",
    "merge",
    "rebuild_call_graph",
    "summarize_changed",
    "vector_deletes",
    "stage_kb",
    "commit_kb",
)


class RecordingControl:
    """Stands in for RunControl: records every safe point and stops at the named one."""

    def __init__(self, stop_at: str | None = None, stop_after: str | None = None) -> None:
        self.stop_at = stop_at
        self.stop_after = stop_after
        self.safe_points: list[str] = []
        self._stop_requested = False

    def checkpoint(self, safe_point: str) -> None:
        self.safe_points.append(safe_point)
        if self._stop_requested or safe_point == self.stop_at:
            raise RunStopped(safe_point)
        if safe_point == self.stop_after:
            self._stop_requested = True


def wait_until(condition, description: str) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not condition():
        assert time.monotonic() < deadline, f"never became true: {description}"
        time.sleep(POLL_INTERVAL_SECONDS)


def refresh_with(service, space_id, prior_status, control):
    return RefreshOrchestrator(
        space_id,
        prior_status,
        kb_manager=service.kb_manager,
        vectors_client=S3VectorsClient(),
        codekb_service=service,
        control=control,
    ).run()


def prepare_incremental_refresh(service, git_remote):
    """A summarized space one commit behind the remote, with the refresh already claimed."""
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    indexed_commit = read_status(service, space_id)["git_commit_hash"]
    git_remote.commit(TREE_V2_CHANGES, "modify, add and remove one file")
    return space_id, indexed_commit, open_refresh_run(service, space_id)


def test_stop_running_refresh_ends_stopped_with_previous_kb(
    service, git_remote, isolated_vector_store, mock_s3vectors
):
    space_id, indexed_commit, prior_status = prepare_incremental_refresh(service, git_remote)
    canonical_before = read_space_object(service, space_id, "knowledge_base.json")
    vectors_before = set(isolated_vector_store)
    written_before = len(mock_s3vectors.put_vectors.call_args_list)
    control = RecordingControl(stop_at="vector_deletes")

    result = refresh_with(service, space_id, prior_status, control)

    status = read_status(service, space_id)
    assert result.final_error_step == "vector_deletes"
    assert result.final_error_reason == "stopped"
    assert status["status"] == "STOPPED"
    assert status["error"] == "[refresh] vector_deletes: stopped by user"
    assert status["stop_reason"] == "stopped"
    assert datetime.fromisoformat(status["stopped_at"]).tzinfo is not None
    assert status["git_commit_hash"] == indexed_commit
    assert read_space_object(service, space_id, "knowledge_base.json") == canonical_before
    written = {
        vector["key"]
        for call in mock_s3vectors.put_vectors.call_args_list[written_before:]
        for vector in call.kwargs["vectors"]
    }
    assert written - vectors_before, "the run wrote no vector for a new component"
    assert set(isolated_vector_store) == vectors_before
    last_steps = status["refresh_pipeline_runs"][-1]["steps"]
    assert (last_steps[-1]["step"], last_steps[-1]["status"]) == ("vector_deletes", "failed")
    assert control.safe_points[-1] == "vector_deletes"


@pytest.mark.parametrize("safe_point", REFRESH_STEPS_BEFORE_COMMIT)
def test_every_refresh_step_checks_for_a_stop_before_it_starts(service, git_remote, safe_point):
    space_id, indexed_commit, prior_status = prepare_incremental_refresh(service, git_remote)
    canonical_before = read_space_object(service, space_id, "knowledge_base.json")

    result = refresh_with(service, space_id, prior_status, RecordingControl(stop_at=safe_point))

    status = read_status(service, space_id)
    assert result.final_error_reason == "stopped"
    assert status["status"] == "STOPPED"
    assert status["error"] == f"[refresh] {safe_point}: stopped by user"
    assert status["git_commit_hash"] == indexed_commit
    assert read_space_object(service, space_id, "knowledge_base.json") == canonical_before


def test_the_refresh_checks_each_safe_point_once_and_none_after_commit_kb(service, git_remote):
    space_id, _, prior_status = prepare_incremental_refresh(service, git_remote)
    control = RecordingControl()

    result = refresh_with(service, space_id, prior_status, control)

    assert result.final_error_step is None
    assert control.safe_points == list(REFRESH_STEPS_BEFORE_COMMIT)


def test_stop_ignored_after_commit_kb(service, git_remote):
    space_id, indexed_commit, prior_status = prepare_incremental_refresh(service, git_remote)
    control = RecordingControl(stop_after="commit_kb")

    result = refresh_with(service, space_id, prior_status, control)

    status = read_status(service, space_id)
    assert result.final_error_step is None
    assert status["status"] == "READY"
    assert status["git_commit_hash"] != indexed_commit
    assert "stop_reason" not in status


def test_a_stopped_refresh_at_the_same_commit_is_not_treated_as_unchanged(service, git_remote):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    prior_status = {**open_refresh_run(service, space_id), "status": "STOPPED"}

    refresh_with(service, space_id, prior_status, RecordingControl())

    steps = [step["step"] for step in read_status(service, space_id)["refresh_pipeline_runs"][-1]["steps"]]
    assert "unchanged" not in steps
    assert "parse_changed" in steps


def test_a_refresh_without_a_run_control_runs_as_before(service, git_remote):
    space_id, _, prior_status = prepare_incremental_refresh(service, git_remote)

    result = refresh_with(service, space_id, prior_status, None)

    assert result.final_error_step is None
    assert read_status(service, space_id)["status"] == "READY"


def test_refresh_from_stopped_allowed_and_clears_the_stop_record(service, monkeypatch):
    space_id = "refresh-after-stop"
    write_status(
        service,
        space_id,
        {
            "space_id": space_id,
            "status": "STOPPED",
            "error": "[refresh] merge: stopped by user",
            "stop_reason": "stopped",
            "stopped_at": "2026-01-01T00:00:00+00:00",
            "git_url": support.GIT_URL,
            "git_commit_hash": "old",
        },
    )
    monkeypatch.setattr("src.service.space_runs.build_git_env", lambda url, sub: {})
    monkeypatch.setattr(service, "_run_refresh_pipeline", lambda *args, **kwargs: None)

    assert service.refresh_space(space_id)["status"] == "SUBMITTED"

    status = read_status(service, space_id)
    assert status["status"] == "REFRESHING"
    assert not {"error", "stop_reason", "stopped_at"} & set(status)
    wait_until(lambda: service.space_lock.peek(space_id) is None, "the lock is released")


# ── the run control reaches the job ──────────────────────────────────────


def test_run_locked_hands_a_stoppable_job_its_run_control(service):
    from src.service.pipeline_pool import pipeline_pool
    from src.service.space_lock_scope import run_locked

    space_id = "run-control-handover"
    write_status(service, space_id, {"space_id": space_id, "status": "ANALYZING"})
    service.space_lock.stop_poll_seconds = 0
    stopped_at: list[str] = []
    finished = threading.Event()

    def job(*, control: RunControl) -> None:
        control.checkpoint("before_the_request")
        service.space_lock.request_stop(space_id)
        try:
            control.checkpoint("after_the_request")
        except RunStopped as exc:
            stopped_at.append(exc.safe_point)
        finished.set()

    lease = service.space_lock.acquire(space_id, "analysis")
    with pipeline_pool().reserve("analysis", space_id) as slot:
        run_locked(service.space_lock, lease, slot, job, stoppable=True)

    assert finished.wait(WAIT_SECONDS)
    assert stopped_at == ["after_the_request"]
    wait_until(lambda: service.space_lock.peek(space_id) is None, "the lock is released")


def test_run_locked_does_not_hand_a_control_to_a_job_that_cannot_stop(service):
    from src.service.pipeline_pool import pipeline_pool
    from src.service.space_lock_scope import run_locked

    space_id = "run-control-not-stoppable"
    write_status(service, space_id, {"space_id": space_id, "status": "READY"})
    ran = threading.Event()

    def job() -> None:
        ran.set()

    lease = service.space_lock.acquire(space_id, "overview")
    with pipeline_pool().reserve("overview", space_id) as slot:
        run_locked(service.space_lock, lease, slot, job)

    assert ran.wait(WAIT_SECONDS)
    wait_until(lambda: service.space_lock.peek(space_id) is None, "the lock is released")


# ── the stop route ───────────────────────────────────────────────────────


def build_app(*, gates_open: bool) -> FastAPI:
    app = FastAPI()
    app.include_router(spaces.router, prefix="/api/spaces")
    app.include_router(analysis.router, prefix="/api/spaces")
    app.include_router(run_control.router, prefix="/api/spaces")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    if gates_open:
        app.dependency_overrides[gate_write] = lambda: None
        app.dependency_overrides[gate_read] = lambda: None
    return app


@pytest.fixture
def client(service, monkeypatch):
    monkeypatch.setattr("src.service.space_runs.build_git_env", lambda url, sub: {})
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


@contextlib.contextmanager
def summarization_held_open(mock_bedrock_runtime):
    """Hold every summarization call until released; embedding calls pass straight through."""
    entered = threading.Event()
    release = threading.Event()
    answer = mock_bedrock_runtime.invoke_model.side_effect

    def gated(**request):
        if "titan" not in request["modelId"]:
            entered.set()
            assert release.wait(WAIT_SECONDS), "the held summarization call was never released"
        return answer(**request)

    mock_bedrock_runtime.invoke_model.side_effect = gated
    try:
        yield entered, release
    finally:
        release.set()
        mock_bedrock_runtime.invoke_model.side_effect = answer


def test_stop_through_the_route_ends_a_running_refresh_stopped(
    service, client, git_remote, mock_bedrock_runtime, isolated_vector_store
):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    indexed_commit = read_status(service, space_id)["git_commit_hash"]
    canonical_before = read_space_object(service, space_id, "knowledge_base.json")
    vectors_before = set(isolated_vector_store)
    git_remote.commit(TREE_V2_CHANGES, "modify, add and remove one file")
    # Every safe point reads the lock, so the stop lands at the first one after the request.
    service.space_lock.stop_poll_seconds = 0

    with summarization_held_open(mock_bedrock_runtime) as (entered, release):
        assert client.post(f"/api/spaces/{space_id}/refresh").status_code == 202
        assert entered.wait(WAIT_SECONDS)
        response = client.post(f"/api/spaces/{space_id}/stop")
        release.set()

    assert response.status_code == 202
    assert response.json() == {"stopping": True, "operation": "refresh"}
    wait_until(lambda: read_status(service, space_id)["status"] == "STOPPED", "status STOPPED")
    wait_until(lambda: service.space_lock.peek(space_id) is None, "the lock is released")
    status = read_status(service, space_id)
    assert status["stop_reason"] == "stopped"
    assert status["git_commit_hash"] == indexed_commit
    assert read_space_object(service, space_id, "knowledge_base.json") == canonical_before
    assert set(isolated_vector_store) == vectors_before
    actions = [(entry["action"], entry["outcome"]) for entry in entries_for(
        service.kb_manager.s3_client, space_id
    )]
    assert ("space.stop", "allowed") in actions


def test_a_repeated_stop_while_stopping_is_accepted_again(service, client):
    space_id = "stop-repeated"
    write_status(service, space_id, {"space_id": space_id, "status": "REFRESHING"})
    lease = service.space_lock.acquire(space_id, "refresh")

    first = client.post(f"/api/spaces/{space_id}/stop")
    repeated = client.post(f"/api/spaces/{space_id}/stop")

    assert first.status_code == repeated.status_code == 202
    assert first.json() == repeated.json() == {"stopping": True, "operation": "refresh"}
    assert service.space_lock.peek(space_id).stop_requested is True
    service.space_lock.release(lease)


def test_stop_idle_space_nothing_to_stop(service, client):
    space_id = "stop-idle-space"
    write_status(service, space_id, {"space_id": space_id, "status": "READY"})

    response = client.post(f"/api/spaces/{space_id}/stop")

    assert response.status_code == 200
    assert response.json() == {"stopping": False, "reason": "nothing_to_stop"}
    entries = wait_for_entries(
        service.kb_manager.s3_client, space_id, lambda found: len(found) == 2
    )
    assert [(entry["action"], entry["outcome"]) for entry in entries] == [
        ("space.stop", "allowed"),
        ("space.stop", "failed"),
    ]
    assert entries[1]["detail"] == {"reason": "nothing_to_stop"}


@pytest.mark.parametrize("operation", ["overview", "settings", "delete"])
def test_stop_does_not_touch_an_operation_that_is_not_a_run(service, client, operation):
    space_id = f"stop-not-a-run-{operation}"
    write_status(service, space_id, {"space_id": space_id, "status": "READY"})
    lease = service.space_lock.acquire(space_id, operation)

    response = client.post(f"/api/spaces/{space_id}/stop")

    assert response.status_code == 200
    assert response.json() == {"stopping": False, "reason": "nothing_to_stop"}
    assert service.space_lock.peek(space_id).stop_requested is False
    service.space_lock.release(lease)


def test_stop_on_an_expired_lease_is_nothing_to_stop(service, client):
    space_id = "stop-expired-lease"
    write_status(service, space_id, {"space_id": space_id, "status": "REFRESHING"})
    lease = service.space_lock.acquire(space_id, "refresh")
    real_clock = service.space_lock._clock
    service.space_lock._clock = lambda: datetime.now(timezone.utc).replace(year=2100)

    response = client.post(f"/api/spaces/{space_id}/stop")

    assert response.status_code == 200
    assert response.json() == {"stopping": False, "reason": "nothing_to_stop"}
    assert service.space_lock.peek(space_id).stop_requested is False
    service.space_lock._clock = real_clock
    service.space_lock.release(lease)


def test_stop_unknown_space_is_404(service, client):
    response = client.post("/api/spaces/stop-no-such-space/stop")

    assert response.status_code == 404
    assert service.space_lock.peek("stop-no-such-space") is None


def test_stop_read_only_user_403(service, gated_client):
    space_id = "stop-read-only"
    write_status(service, space_id, {"space_id": space_id, "status": "REFRESHING"})
    lease = service.space_lock.acquire(space_id, "refresh")

    with (
        patch("src.api.gates.current_auth_context"),
        patch("src.api.gates.repo_access.can_write", side_effect=WriteDenied()),
    ):
        response = gated_client.post(f"/api/spaces/{space_id}/stop")

    assert response.status_code == 403
    assert service.space_lock.peek(space_id).stop_requested is False
    (entry,) = entries_for(service.kb_manager.s3_client, space_id)
    assert (entry["action"], entry["outcome"]) == ("space.stop", "denied")
    assert entry["detail"] == {"reason": "write_denied"}
    service.space_lock.release(lease)


def test_stop_with_an_unreadable_lock_is_503_and_changes_nothing(service, client, monkeypatch):
    space_id = "stop-lock-unreadable"
    write_status(service, space_id, {"space_id": space_id, "status": "REFRESHING"})

    def unreadable(*args, **kwargs):
        raise ConditionalStoreError("bucket unreachable")

    monkeypatch.setattr(service.space_lock._store, "read_json", unreadable)

    response = client.post(f"/api/spaces/{space_id}/stop")

    assert response.status_code == 503
    assert read_status(service, space_id)["status"] == "REFRESHING"


def test_stop_is_a_declared_audit_action():
    from src.api.gates import ROUTE_ACTIONS

    assert ROUTE_ACTIONS["stop_run"] == "space.stop"


def test_a_stopped_space_is_described_from_its_status_like_a_failed_refresh(service):
    space_id = "stopped-space-details"
    write_status(
        service,
        space_id,
        {
            "space_id": space_id,
            "status": "STOPPED",
            "component_count": 7,
            "source_directory": "/cache/stopped-space-details",
            "git_url": support.GIT_URL,
        },
    )

    details = service.get_space(space_id)

    assert details["component_count"] == 7
    assert details["source_directory"] == "/cache/stopped-space-details"
