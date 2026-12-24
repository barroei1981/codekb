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
from types import SimpleNamespace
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
from src.service.errors import ServiceError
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
        self.lease = SimpleNamespace(record=SimpleNamespace(run_id="recording-control-run"))

    def mark_checkpoint(self) -> None:
        """A real RunControl flags the lock; there is none here."""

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
    driver_safe_points = [point for point in control.safe_points if point != "summarize"]
    assert driver_safe_points == list(REFRESH_STEPS_BEFORE_COMMIT)
    assert control.safe_points[-1] == "commit_kb"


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
            "failure_reason": "shutdown",
            "resume_pending": True,
            "git_url": support.GIT_URL,
            "git_commit_hash": "old",
        },
    )
    monkeypatch.setattr("src.service.space_runs.build_git_env", lambda url, sub: {})
    monkeypatch.setattr(service, "_run_refresh_pipeline", lambda *args, **kwargs: None)

    assert service.refresh_space(space_id)["status"] == "SUBMITTED"

    status = read_status(service, space_id)
    assert status["status"] == "REFRESHING"
    cleared = {"error", "stop_reason", "stopped_at", "failure_reason", "resume_pending"}
    assert not cleared & set(status)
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


def test_stop_on_an_expired_lease_holding_a_checkpoint_is_requested(service, client):
    space_id = "stop-pending-resume"
    write_status(service, space_id, {"space_id": space_id, "status": "REFRESHING"})
    lease = service.space_lock.acquire(space_id, "refresh")
    service.space_lock.mark_checkpoint(lease)
    real_clock = service.space_lock._clock
    service.space_lock._clock = lambda: datetime.now(timezone.utc).replace(year=2100)

    response = client.post(f"/api/spaces/{space_id}/stop")

    assert response.status_code == 202
    assert response.json() == {"stopping": True, "operation": "refresh"}
    assert service.space_lock.peek(space_id).stop_requested is True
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


# ── the analysis and the summarization batches ──────────────────────────

ANALYSIS_SAFE_POINTS = ("acquire_source", "analyze", "finalize")


class StopOnCheckpointNumber:
    """Raises RunStopped at the nth checkpoint of any kind, counting from one."""

    def __init__(self, number: int) -> None:
        self.number = number
        self.calls = 0

    def checkpoint(self, safe_point: str) -> None:
        self.calls += 1
        if self.calls >= self.number:
            raise RunStopped(safe_point)


class IndependentFunctions:
    """The slice of the service a summarizer reads for functions that call nothing."""

    def __init__(self, by_depth: dict[int, list[str]]) -> None:
        self.by_depth = by_depth
        self.indexed: list[str] = []

    def get_max_depth(self, space_id):
        return max(self.by_depth)

    def get_call_depths(self, space_id):
        return {name: depth for depth, names in self.by_depth.items() for name in names}

    def get_components_by_depth(self, space_id, depth):
        return list(self.by_depth.get(depth, []))

    def get_business_relevance_tier(self, space_id, component_id):
        return None

    def get_call_graph_with_source(self, space_id, component_id, depth):
        source = f"def {component_id}(): pass"
        return {"id": component_id, "type": "function", "source": source, "calls": []}

    def get_call_graph_with_source_diagnosed(self, space_id, component_id, depth):
        return self.get_call_graph_with_source(space_id, component_id, depth), None

    def index_component_description(self, space_id, component_id, description):
        self.indexed.append(component_id)
        return f"Stored description for '{component_id}'."


def describe_every_function_in(prompt: str):
    import re

    from src.vector.topdown_summarizer import _OUTCOME_OK

    names = set(re.findall(r'"id": "(\w+)"', prompt)) | set(re.findall(r"def (\w+)\(", prompt))
    return {name: f"{name} described" for name in names}, _OUTCOME_OK


def summarize_with_stop(depth: int, concurrency: int, control) -> tuple[dict, list[str]]:
    import asyncio

    from src.vector.summarizer_stop import end_summary_on_stop
    from src.vector.topdown_summarizer import TopDownSummarizer

    components = ["a", "b", "c", "d", "e", "f"]
    graph = IndependentFunctions({depth: components})
    summarizer = TopDownSummarizer("/tmp/project", "space", codekb_service=graph)
    summarizer._concurrency = concurrency
    summarizer._batch_depth_threshold, summarizer._batch_size = 1, 1
    summarizer._generate_descriptions = describe_every_function_in
    summarizer.on_progress = lambda done, total: None
    end_summary_on_stop(summarizer, control)
    stats = asyncio.run(summarizer.summarize_all(targets=set(components), prior_descriptions={}))
    return stats, graph.indexed


@pytest.mark.parametrize(
    ("depth", "stop_at_checkpoint"),
    [(3, 3), (0, 2)],
    ids=["one component at a time", "in batches"],
)
def test_a_stop_ends_a_sequential_summarization_after_the_item_in_flight(depth, stop_at_checkpoint):
    control = StopOnCheckpointNumber(stop_at_checkpoint)

    stats, indexed = summarize_with_stop(depth, 1, control)

    assert stats["stopped_early"] == "stopped"
    assert len(indexed) == 1
    assert control.calls == stop_at_checkpoint


@pytest.mark.parametrize("depth", [3, 0], ids=["one component at a time", "in batches"])
def test_a_stop_ends_a_concurrent_summarization_and_reports_it(depth):
    # How many calls were already in flight is the pool's timing, so only the ending is asserted.
    stats, _ = summarize_with_stop(depth, 2, StopOnCheckpointNumber(2))

    assert stats["stopped_early"] == "stopped"


def test_a_summarization_without_a_stop_request_completes():
    stats, indexed = summarize_with_stop(3, 1, RecordingControl())

    assert stats["stopped_early"] is None
    assert len(indexed) == 6


def test_a_summarization_without_a_run_control_is_left_alone():
    stats, indexed = summarize_with_stop(3, 1, None)

    assert stats["stopped_early"] is None
    assert len(indexed) == 6


class StopOnceAsked(RecordingControl):
    """Stops at the first safe point reached after ``stop_asked`` is set."""

    stop_asked = False

    def checkpoint(self, safe_point: str) -> None:
        if self.stop_asked:
            raise RunStopped(safe_point)


def summarizer_of_unparseable_replies(control):
    """A summarizer whose model never answers with JSON; the stop is asked during its first call."""
    from src.vector.summarizer_stop import end_summary_on_stop
    from src.vector.topdown_summarizer import _OUTCOME_UNPARSEABLE, TopDownSummarizer

    components = ["a", "b", "c", "d"]
    summarizer = TopDownSummarizer(
        "/tmp/project", "space", codekb_service=IndependentFunctions({0: components})
    )
    model_calls = []

    def answer_without_json(prompt):
        model_calls.append(prompt)
        control.stop_asked = True
        return {}, _OUTCOME_UNPARSEABLE

    summarizer._generate_descriptions = answer_without_json
    end_summary_on_stop(summarizer, control)
    return summarizer, model_calls


@pytest.mark.parametrize("batch_depth_threshold", [-1, 0], ids=["individual", "batched"])
def test_a_stop_ends_the_recovery_of_unparseable_replies(batch_depth_threshold):
    import asyncio

    summarizer, model_calls = summarizer_of_unparseable_replies(StopOnceAsked())
    summarizer._concurrency = 1
    summarizer._batch_depth_threshold, summarizer._batch_size = batch_depth_threshold, 4

    stats = asyncio.run(summarizer.summarize_all())

    assert len(model_calls) == 1
    assert stats["stopped_early"] == "stopped"


def test_a_stop_while_documents_are_described_is_reported(tmp_path):
    from src.core.models import ComponentType
    from src.vector.document_summarizer import summarize_documents

    control = StopOnceAsked()
    summarizer, _ = summarizer_of_unparseable_replies(control)
    summarizer._concurrency = 1
    model_calls = []

    def describe_then_ask_for_stop(prompt, text):
        model_calls.append(text)
        control.stop_asked = True
        return "described", "end_turn"

    summarizer._call_bedrock = describe_then_ask_for_stop
    (tmp_path / "design.md").write_text("Orders are charged once.")
    sections = [
        SimpleNamespace(
            id=name,
            type=ComponentType.DOCUMENT,
            parent_component=None,
            file_path="design.md",
            line_number=1,
            end_line_number=1,
            attributes=SimpleNamespace(signature=name),
        )
        for name in ("first", "second", "third")
    ]
    stats = {"stopped_early": None}

    summarize_documents(summarizer, sections, tmp_path, lambda *_: None, stats)

    assert len(model_calls) == 1
    assert stats["stopped_early"] == "stopped"


def run_first_analysis(service, git_remote, space_id, control, summarize=False):
    """Run the creation pipeline of a new space on this thread, as its worker would."""
    git_remote.commit(TREE_V1, "first version")
    write_status(
        service,
        space_id,
        {"space_id": space_id, "status": "ANALYZING", "git_url": support.GIT_URL},
    )
    source_dir = service._analysis_work_path(space_id)
    service._run_pipeline(
        space_id,
        source_dir,
        summarize,
        False,
        lambda: service._acquire_source_git(space_id, source_dir, support.GIT_URL, "main"),
        control=control,
    )
    return read_status(service, space_id), source_dir


def test_the_analysis_checks_each_safe_point_once(service, git_remote):
    control = RecordingControl()

    status, _ = run_first_analysis(service, git_remote, "analysis-safe-points", control)

    assert status["status"] == "READY"
    assert control.safe_points == list(ANALYSIS_SAFE_POINTS)


@pytest.mark.parametrize("safe_point", ANALYSIS_SAFE_POINTS)
def test_stop_first_analysis_ends_failed_stopped(service, git_remote, safe_point):
    space_id = f"analysis-stopped-at-{safe_point.replace('_', '-')}"

    status, source_dir = run_first_analysis(
        service, git_remote, space_id, RecordingControl(stop_at=safe_point)
    )

    assert status["status"] == "FAILED"
    assert status["error"] == "Analysis stopped by user."
    assert status["stop_reason"] == status["failure_reason"] == "stopped"
    assert status["git_url"] == support.GIT_URL
    assert not source_dir.exists()


def test_a_stop_at_the_end_of_the_business_context_step_ends_the_analysis(service, git_remote):
    def analyze_then_report_business_context(directory, space_id, **kwargs):
        kwargs["on_business_context_status"]("in_progress", None)
        kwargs["on_business_context_status"]("completed", {"domain": "billing"})
        raise AssertionError("the analysis went on after the stop")

    service.orchestrator.analyze_space = analyze_then_report_business_context

    status, _ = run_first_analysis(
        service, git_remote, "analysis-stopped-in-business-context",
        RecordingControl(stop_at="business_context"),
    )

    assert (status["status"], status["error"]) == ("FAILED", "Analysis stopped by user.")
    assert status["stop_reason"] == "stopped"


def test_a_stop_after_the_business_context_call_keeps_its_tokens(service, git_remote):
    git_remote.commit(TREE_V1, "first version")
    space_id = "analysis-stopped-with-usage"
    write_status(
        service,
        space_id,
        {"space_id": space_id, "status": "ANALYZING", "git_url": support.GIT_URL},
    )
    source_dir = service._analysis_work_path(space_id)
    spent = {"by_model": {"model-a": {"input": 70, "output": 9}}}

    with patch("src.analysis.orchestrator.RepoBusinessContextExtractor") as extractor:
        extractor.empty_context.return_value = {}
        extractor.return_value.extract.return_value = {"domain": "billing"}
        extractor.return_value.usage_part.return_value = {"token_usage": spent}
        service._run_pipeline(
            space_id,
            source_dir,
            False,
            True,
            lambda: service._acquire_source_git(space_id, source_dir, support.GIT_URL, "main"),
            control=RecordingControl(stop_at="business_context"),
        )

    status = read_status(service, space_id)
    assert status["stop_reason"] == "stopped"
    assert status["token_usage"]["space_creation"]["totals"] == {
        "input": 70,
        "output": 9,
        "total": 79,
    }


def test_a_stop_during_the_summarization_of_a_new_space_ends_it_failed(
    service, client, git_remote, mock_bedrock_runtime
):
    git_remote.commit(TREE_V1, "first version")
    service.space_lock.stop_poll_seconds = 0

    with summarization_held_open(mock_bedrock_runtime) as (entered, release):
        started = service.start_analysis(
            support.GIT_URL, branch="main", summarize=True, visibility="public"
        )
        space_id = started["space_id"]
        assert entered.wait(WAIT_SECONDS)
        response = client.post(f"/api/spaces/{space_id}/stop")
        release.set()

    assert response.status_code == 202
    assert response.json() == {"stopping": True, "operation": "analysis"}
    wait_until(lambda: read_status(service, space_id)["status"] == "FAILED", "status FAILED")
    wait_until(lambda: service.space_lock.peek(space_id) is None, "the lock is released")
    status = read_status(service, space_id)
    assert status["error"] == "Analysis stopped by user."
    assert status["stop_reason"] == "stopped"
    summarize_step = next(step for step in status["pipeline_steps"] if step["step"] == "summarize")
    assert summarize_step["status"] == "in_progress"
    assert "summarize_error" not in status
    assert status["token_usage"]["space_creation"]["totals"]["total"] > 0


def test_a_stop_during_the_refresh_summarization_ends_it_stopped_there(
    service, client, git_remote, mock_bedrock_runtime, isolated_vector_store
):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    vectors_before = set(isolated_vector_store)
    canonical_before = read_space_object(service, space_id, "knowledge_base.json")
    git_remote.commit(TREE_V2_CHANGES, "modify, add and remove one file")
    service.space_lock.stop_poll_seconds = 0

    with summarization_held_open(mock_bedrock_runtime) as (entered, release):
        assert client.post(f"/api/spaces/{space_id}/refresh").status_code == 202
        assert entered.wait(WAIT_SECONDS)
        assert client.post(f"/api/spaces/{space_id}/stop").status_code == 202
        release.set()

    wait_until(lambda: read_status(service, space_id)["status"] == "STOPPED", "status STOPPED")
    status = read_status(service, space_id)
    assert status["error"] == "[refresh] summarize_changed: stopped by user"
    assert read_space_object(service, space_id, "knowledge_base.json") == canonical_before
    assert set(isolated_vector_store) == vectors_before
    wait_until(lambda: service.space_lock.peek(space_id) is None, "the lock is released")


@pytest.mark.parametrize("operation", ["analysis", "upload_analysis"])
def test_stop_flags_a_new_space_analysis_whichever_way_it_started(service, client, operation):
    space_id = f"stop-flag-{operation.replace('_', '-')}"
    write_status(service, space_id, {"space_id": space_id, "status": "ANALYZING"})
    lease = service.space_lock.acquire(space_id, operation)

    response = client.post(f"/api/spaces/{space_id}/stop")

    assert response.status_code == 202
    assert response.json() == {"stopping": True, "operation": operation}
    assert service.space_lock.peek(space_id).stop_requested is True
    service.space_lock.release(lease)


def test_both_ways_of_starting_an_analysis_hand_the_pipeline_its_run_control(
    service, git_remote, monkeypatch
):
    received: dict[str, object] = {}
    both_started = threading.Event()

    def record_control(kind):
        def pipeline(*args, control=None, **kwargs):
            received[kind] = control
            if len(received) == 2:
                both_started.set()

        return pipeline

    git_remote.commit(TREE_V1, "first version")
    monkeypatch.setattr(service, "_run_pipeline", record_control("git"))
    service.start_analysis(support.GIT_URL, branch="main", visibility="public")
    upload_id = service.generate_upload_url("Stop Upload", actor_sub="sub-1")["space_id"]
    service.kb_manager.s3_client.put_object(
        Bucket=service.kb_manager._get_s3_bucket(), Key=service._upload_s3_key(upload_id), Body=b"zip"
    )
    monkeypatch.setattr(service, "_run_pipeline", record_control("upload"))
    service.start_upload_analysis(upload_id, "Stop Upload", actor_sub="sub-1")

    assert both_started.wait(WAIT_SECONDS)
    assert all(isinstance(control, RunControl) for control in received.values())


# ── a stopped space is queryable ─────────────────────────────────────────


def test_stopped_is_queryable(service):
    from src.service.codekb_service import QUERYABLE_STATUSES

    assert QUERYABLE_STATUSES == frozenset({"READY", "REFRESH_FAILED", "STOPPED"})
    write_status(service, "stopped-member", {"space_id": "stopped-member", "status": "STOPPED"})
    write_status(service, "analyzing-member", {"space_id": "analyzing-member", "status": "ANALYZING"})

    service.hyperspaces._validate_hyperspace_members(["stopped-member"])
    with pytest.raises(ServiceError, match="not READY"):
        service.hyperspaces._validate_hyperspace_members(["analyzing-member"])


def test_the_agents_all_spaces_scope_includes_a_stopped_space(monkeypatch):
    import contextvars
    from unittest.mock import MagicMock

    from src.agent import codekb_agent

    listing = MagicMock()
    listing.list_spaces.return_value = [
        {"space_id": "stopped", "status": "STOPPED"},
        {"space_id": "analyzing", "status": "ANALYZING"},
    ]
    monkeypatch.setattr(codekb_agent, "_codekb_service", listing)

    def resolve_in_an_unscoped_context() -> list[str]:
        # Another test may have left a scope on this thread's context; none is set here.
        codekb_agent._current_space_ids_var.set(None)
        codekb_agent._resolved_space_ids_var.set(None)
        return codekb_agent._sids()

    assert contextvars.copy_context().run(resolve_in_an_unscoped_context) == ["stopped"]


def failing_first_analysis(service, git_remote, space_id, *, summarize, omit_low):
    git_remote.commit(TREE_V1, "first version")
    write_status(
        service,
        space_id,
        {"space_id": space_id, "status": "ANALYZING", "git_url": support.GIT_URL},
    )
    source_dir = service._analysis_work_path(space_id)
    service._run_pipeline(
        space_id,
        source_dir,
        summarize,
        omit_low,
        lambda: service._acquire_source_git(space_id, source_dir, support.GIT_URL, "main"),
    )
    return read_status(service, space_id)


SPENT = {"by_model": {"model-a": {"input": 70, "output": 9}}}
SPENT_TOTALS = {"input": 70, "output": 9, "total": 79}


def test_an_analysis_that_fails_keeps_the_tokens_of_its_model_calls(service, git_remote):
    with (
        patch("src.analysis.orchestrator.RepoBusinessContextExtractor") as extractor,
        patch(
            "src.analysis.orchestrator.BusinessRelevanceAnalyzer",
            side_effect=RuntimeError("scoring broke"),
        ),
    ):
        extractor.empty_context.return_value = {}
        extractor.return_value.extract.return_value = {"domain": "billing"}
        extractor.return_value.usage_part.return_value = {"token_usage": SPENT}
        status = failing_first_analysis(
            service, git_remote, "analysis-failed-with-usage", summarize=False, omit_low=True
        )

    assert (status["status"], status["error"]) == ("FAILED", "scoring broke")
    assert status["token_usage"]["space_creation"]["totals"] == SPENT_TOTALS


def test_a_failed_summarization_keeps_the_tokens_of_its_model_calls(service, git_remote):
    async def spend_then_fail(summarizer, **_):
        summarizer.token_usage.add("model-a", input=70, output=9)
        raise RuntimeError("summarization broke")

    with patch(
        "src.vector.topdown_summarizer.TopDownSummarizer.summarize_all", new=spend_then_fail
    ):
        status = failing_first_analysis(
            service, git_remote, "summary-failed-with-usage", summarize=True, omit_low=False
        )

    assert status["status"] == "FAILED"
    assert status["token_usage"]["space_creation"]["totals"] == SPENT_TOTALS


def test_a_running_analysis_records_the_tokens_it_has_spent_so_far(service, git_remote):
    recorded: dict[str, dict] = {}
    space_id = "analysis-usage-mid-run"

    def scoring_reads_the_status(business_context):
        recorded["after business context"] = read_status(service, space_id).get("token_usage")
        raise RuntimeError("stop here")

    async def summarize_reports_progress(summarizer, **_):
        summarizer.token_usage.add("model-a", input=70, output=9)
        summarizer.on_progress(1, 2)
        recorded["during summarization"] = read_status(service, "summary-usage-mid-run").get(
            "token_usage"
        )
        raise RuntimeError("stop here")

    with (
        patch("src.analysis.orchestrator.RepoBusinessContextExtractor") as extractor,
        patch(
            "src.analysis.orchestrator.BusinessRelevanceAnalyzer",
            side_effect=scoring_reads_the_status,
        ),
    ):
        extractor.empty_context.return_value = {}
        extractor.return_value.extract.return_value = {"domain": "billing"}
        extractor.return_value.usage_part.return_value = {"token_usage": SPENT}
        failing_first_analysis(service, git_remote, space_id, summarize=False, omit_low=True)
    with patch(
        "src.vector.topdown_summarizer.TopDownSummarizer.summarize_all",
        new=summarize_reports_progress,
    ):
        git_remote.commit(TREE_V2_CHANGES, "another version")
        failing_first_analysis(
            service, git_remote, "summary-usage-mid-run", summarize=True, omit_low=False
        )

    for when in ("after business context", "during summarization"):
        assert recorded[when]["space_creation"]["totals"] == SPENT_TOTALS, when
