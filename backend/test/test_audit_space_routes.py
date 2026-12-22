"""Audit entries written around the space routes: before the change, at its end, and on denial."""

import json
import logging
import threading
import time
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.app import authz_exception_handler
from src.api.gates import gate_read, gate_write
from src.api.routes import analysis, spaces
from src.authz.errors import AuthzError, ReadDenied, WriteDenied
from src.persistence.conditional_store import ConditionalStoreError
from src.service.codekb_service import CodeKBService, SpaceBusyError
from test.audit_support import entries_for, wait_for_entries

GIT_URL = "https://example.com/r.git"
LOCAL_DEV = {"subject": "local-dev", "auth_mode": "local_dev"}


def _outcomes(entries: list[dict]) -> list[str]:
    return [entry["outcome"] for entry in entries]


def _seed_space(svc: CodeKBService, space_id: str, status: str = "READY", **extra) -> None:
    svc.kb_manager.s3_client.put_object(
        Bucket=svc.kb_manager._get_s3_bucket(),
        Key=f"spaces/{space_id}/status.json",
        Body=json.dumps(
            {"space_id": space_id, "status": status, "git_url": GIT_URL, **extra}
        ).encode("utf-8"),
        ContentType="application/json",
    )


def _wait_until(predicate, timeout=10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def svc(monkeypatch) -> CodeKBService:
    service = CodeKBService.instance()
    monkeypatch.setattr("src.service.space_runs.build_git_env", lambda url, sub: {})
    return service


def _app(*, gates_open: bool) -> FastAPI:
    app = FastAPI()
    app.include_router(spaces.router, prefix="/api/spaces")
    app.include_router(analysis.router, prefix="/api/spaces")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    if gates_open:
        app.dependency_overrides[gate_write] = lambda: None
        app.dependency_overrides[gate_read] = lambda: None
    return app


@pytest.fixture
def client(svc):
    with patch.object(auth_mod, "_REQUIRE_AUTH", False):
        with TestClient(_app(gates_open=True), raise_server_exceptions=False) as test_client:
            yield test_client


@pytest.fixture
def gated_client(svc):
    with (
        patch.object(auth_mod, "_REQUIRE_AUTH", False),
        patch("src.api.gates.require_authorization", return_value=True),
    ):
        with TestClient(_app(gates_open=False), raise_server_exceptions=False) as test_client:
            yield test_client


@pytest.fixture
def blocked_refresh(svc, monkeypatch):
    """A refresh worker that holds the run open until released."""
    release = threading.Event()

    def blocking_worker(space_id, prior_status, git_env=None, control=None):
        release.wait(10)

    monkeypatch.setattr(svc, "_run_refresh_pipeline", blocking_worker)
    yield release
    release.set()


def test_delete_space_writes_allowed_and_succeeded_entries(svc, client, monkeypatch):
    _seed_space(svc, "audit-delete-ok")

    async def delete_finishing(space_id):
        svc.status_store.locks_held_across_calls.release(space_id)

    monkeypatch.setattr(svc, "delete_space", delete_finishing)

    assert client.delete("/api/spaces/audit-delete-ok").status_code == 202

    entries = wait_for_entries(
        svc.kb_manager.s3_client, "audit-delete-ok", lambda found: len(found) == 2
    )
    assert _outcomes(entries) == ["allowed", "succeeded"]
    for entry in entries:
        assert entry["actor"] == LOCAL_DEV
        assert entry["action"] == "space.delete"
        assert entry["object"] == {"type": "space", "id": "audit-delete-ok"}
        assert entry["time"].endswith("+00:00")


def test_delete_that_fails_in_the_background_writes_a_failed_entry(svc, client, monkeypatch):
    _seed_space(svc, "audit-delete-fails")

    async def delete_failing(space_id):
        svc.status_store.locks_held_across_calls.release(space_id)
        raise RuntimeError("cleanup of https://user:hunter2@host/r.git broke")

    monkeypatch.setattr(svc, "delete_space", delete_failing)

    assert client.delete("/api/spaces/audit-delete-fails").status_code == 202

    entries = wait_for_entries(
        svc.kb_manager.s3_client, "audit-delete-fails", lambda found: len(found) == 2
    )
    assert _outcomes(entries) == ["allowed", "failed"]
    assert "hunter2" not in json.dumps(entries)
    assert "cleanup of https://host/r.git broke" in entries[1]["detail"]["error"]


def test_refresh_completion_is_written_when_the_job_ends_not_before(
    svc, client, blocked_refresh
):
    _seed_space(svc, "audit-refresh-ok")

    assert client.post("/api/spaces/audit-refresh-ok/refresh").status_code == 202

    assert _outcomes(entries_for(svc.kb_manager.s3_client, "audit-refresh-ok")) == ["allowed"]
    blocked_refresh.set()
    entries = wait_for_entries(
        svc.kb_manager.s3_client, "audit-refresh-ok", lambda found: len(found) == 2
    )
    assert _outcomes(entries) == ["allowed", "succeeded"]
    assert {entry["action"] for entry in entries} == {"space.refresh"}


def test_refresh_that_ends_in_refresh_failed_writes_a_failed_entry(svc, client, monkeypatch):
    _seed_space(svc, "audit-refresh-fails")

    def failing_worker(space_id, prior_status, git_env=None, control=None):
        svc._write_status(
            space_id,
            {**prior_status, "status": "REFRESH_FAILED", "error": "clone of https://a:b@h/r failed"},
        )

    monkeypatch.setattr(svc, "_run_refresh_pipeline", failing_worker)

    assert client.post("/api/spaces/audit-refresh-fails/refresh").status_code == 202

    entries = wait_for_entries(
        svc.kb_manager.s3_client, "audit-refresh-fails", lambda found: len(found) == 2
    )
    assert _outcomes(entries) == ["allowed", "failed"]
    assert entries[1]["detail"] == {"error": "clone of https://h/r failed"}


def test_refresh_stopped_by_a_user_writes_a_failed_entry(svc, client, monkeypatch):
    _seed_space(svc, "audit-refresh-stopped")

    def stopped_worker(space_id, prior_status, git_env=None, control=None):
        svc._write_status(
            space_id,
            {
                **prior_status,
                "status": "STOPPED",
                "error": "[refresh] merge: stopped by user",
                "stop_reason": "stopped",
            },
        )

    monkeypatch.setattr(svc, "_run_refresh_pipeline", stopped_worker)

    assert client.post("/api/spaces/audit-refresh-stopped/refresh").status_code == 202

    entries = wait_for_entries(
        svc.kb_manager.s3_client, "audit-refresh-stopped", lambda found: len(found) == 2
    )
    assert _outcomes(entries) == ["allowed", "failed"]
    assert entries[1]["detail"] == {"error": "[refresh] merge: stopped by user"}


def test_refresh_refused_for_a_busy_space_writes_a_denied_entry(svc, client, blocked_refresh):
    _seed_space(svc, "audit-refresh-busy")
    assert client.post("/api/spaces/audit-refresh-busy/refresh").status_code == 202

    assert client.post("/api/spaces/audit-refresh-busy/refresh").status_code == 409

    entries = entries_for(svc.kb_manager.s3_client, "audit-refresh-busy")
    assert _outcomes(entries) == ["allowed", "allowed", "denied"]
    assert entries[2]["detail"] == {"reason": "space_busy", "operation": "refresh"}


def test_refresh_refused_for_the_space_state_writes_a_failed_entry(svc, client):
    _seed_space(svc, "audit-refresh-not-ready", status="FAILED")

    assert client.post("/api/spaces/audit-refresh-not-ready/refresh").status_code == 409

    entries = entries_for(svc.kb_manager.s3_client, "audit-refresh-not-ready")
    assert _outcomes(entries) == ["allowed", "failed"]
    assert "not ready" in entries[1]["detail"]["error"]


def test_overview_generation_ending_failed_writes_a_failed_entry(svc, client, monkeypatch):
    _seed_space(svc, "audit-overview-fails")

    def failing_overview(space_id):
        svc._write_status(
            space_id,
            {**svc._read_status(space_id), "overview_status": "failed", "overview_error": "boom"},
        )

    monkeypatch.setattr(svc, "_run_space_overview", failing_overview)

    assert client.post("/api/spaces/audit-overview-fails/generate-overview").status_code == 202

    entries = wait_for_entries(
        svc.kb_manager.s3_client, "audit-overview-fails", lambda found: len(found) == 2
    )
    assert _outcomes(entries) == ["allowed", "failed"]
    assert {entry["action"] for entry in entries} == {"space.overview"}
    assert entries[1]["detail"] == {"error": "boom"}


def test_create_space_writes_allowed_and_a_completion_naming_the_new_space(
    svc, client, monkeypatch
):
    monkeypatch.setattr("src.api.gates.require_authorization", lambda: False)
    monkeypatch.setattr("src.service.space_runs.validate_git_url", lambda url: url)
    monkeypatch.setattr("src.service.space_runs.lookup_repo_visibility", lambda url, sub: "public")
    monkeypatch.setattr(svc, "_run_pipeline", lambda *args, **kwargs: None)
    git_url = "https://user:tok-3n@example.com/audit-create.git"

    response = client.post("/api/spaces", json={"git_url": git_url, "branch": "main"})

    assert response.status_code == 201, response.text
    space_id = response.json()["space_id"]
    completed = wait_for_entries(svc.kb_manager.s3_client, space_id, lambda found: len(found) == 1)
    assert (completed[0]["action"], completed[0]["outcome"]) == ("space.create", "succeeded")
    (allowed,) = [
        entry
        for entry in entries_for(svc.kb_manager.s3_client, "new")
        if entry["detail"] and entry["detail"].get("git_url", "").endswith("/audit-create.git")
    ]
    assert allowed["outcome"] == "allowed" and allowed["detail"]["branch"] == "main"
    assert "tok-3n" not in json.dumps(allowed)


def test_upload_url_writes_allowed_then_succeeded_naming_the_new_space(svc, client, monkeypatch):
    monkeypatch.setattr("src.api.routes.spaces.zip_upload_enabled", lambda: True)

    response = client.post("/api/spaces/upload-url", json={"space_name": "Audit Upload Space"})

    assert response.status_code == 200, response.text
    space_id = response.json()["space_id"]
    (completed,) = entries_for(svc.kb_manager.s3_client, space_id)
    assert (completed["action"], completed["outcome"]) == ("space.upload_create", "succeeded")


def test_upload_analysis_refused_for_a_busy_space_writes_a_denied_entry(svc, client, monkeypatch):
    monkeypatch.setattr("src.api.routes.spaces.zip_upload_enabled", lambda: True)

    def busy(**kwargs):
        raise SpaceBusyError(kwargs["space_id"], operation="refresh", since="2031-01-01T00:00:00+00:00")

    monkeypatch.setattr(svc, "start_upload_analysis", busy)

    response = client.post(
        "/api/spaces/upload", json={"space_id": "audit-upload-busy", "space_name": "Busy"}
    )

    assert response.status_code == 409
    entries = entries_for(svc.kb_manager.s3_client, "audit-upload-busy")
    assert _outcomes(entries) == ["allowed", "denied"]
    assert entries[1]["detail"] == {"reason": "space_busy", "operation": "refresh"}


def test_create_refused_for_no_repository_access_writes_a_denied_entry(svc, gated_client):
    git_url = "https://github.com/o/audit-create-denied.git"
    with (
        patch("src.api.gates.current_auth_context"),
        patch("src.api.gates.validate_git_url", lambda url: url),
        patch("src.api.gates.lookup_repo_visibility", return_value="private"),
        patch("src.api.gates.repo_access.can_read", side_effect=ReadDenied()),
    ):
        response = gated_client.post("/api/spaces", json={"git_url": git_url})

    assert response.status_code == 403
    (entry,) = [
        found
        for found in entries_for(svc.kb_manager.s3_client, "new")
        if found["detail"] == {"reason": "repo_read_denied"}
    ]
    assert (entry["action"], entry["outcome"]) == ("space.create", "denied")


def test_audit_unavailable_refuses_change_with_503(svc, client, monkeypatch):
    _seed_space(svc, "audit-store-down")
    started = []
    monkeypatch.setattr(svc, "_run_refresh_pipeline", lambda *args, **kwargs: started.append(1))

    def unreachable(*args, **kwargs):
        raise ConditionalStoreError("bucket unreachable")

    monkeypatch.setattr(svc.audit._store, "put", unreachable)

    response = client.post("/api/spaces/audit-store-down/refresh")

    assert response.status_code == 503
    assert response.json() == {"detail": "The audit log is unavailable; the change was not started."}
    assert svc._read_status("audit-store-down")["status"] == "READY"
    assert svc.space_lock.peek("audit-store-down") is None
    assert started == []


def test_completion_failure_is_logged_not_raised(svc, client, blocked_refresh, monkeypatch, caplog):
    _seed_space(svc, "audit-completion-down")
    real_put = svc.audit._store.put
    completion_attempted = threading.Event()

    def put_failing_after_the_first(key_time, entry_id, body):
        if body["outcome"] == "allowed":
            return real_put(key_time, entry_id, body)
        completion_attempted.set()
        raise ConditionalStoreError("bucket unreachable")

    monkeypatch.setattr(svc.audit._store, "put", put_failing_after_the_first)

    with caplog.at_level(logging.ERROR, logger="src.service.audit_log"):
        assert client.post("/api/spaces/audit-completion-down/refresh").status_code == 202
        blocked_refresh.set()
        assert completion_attempted.wait(10)
        assert _wait_until(lambda: "audit entry not written" in caplog.text)

    assert _wait_until(lambda: svc.space_lock.peek("audit-completion-down") is None)
    assert _outcomes(entries_for(svc.kb_manager.s3_client, "audit-completion-down")) == ["allowed"]


def test_write_denied_writes_denied_entry(svc, gated_client):
    _seed_space(svc, "audit-write-denied")
    with (
        patch("src.api.gates.current_auth_context"),
        patch("src.api.gates.repo_access.can_write", side_effect=WriteDenied()),
    ):
        response = gated_client.post("/api/spaces/audit-write-denied/refresh")

    assert response.status_code == 403
    (entry,) = entries_for(svc.kb_manager.s3_client, "audit-write-denied")
    assert (entry["action"], entry["outcome"]) == ("space.refresh", "denied")
    assert entry["detail"] == {"reason": "write_denied"}
    assert entry["actor"] == LOCAL_DEV


def test_denied_delete_and_overview_name_their_own_action(svc, gated_client):
    _seed_space(svc, "audit-denied-actions")
    with (
        patch("src.api.gates.current_auth_context"),
        patch("src.api.gates.repo_access.can_write", side_effect=WriteDenied()),
    ):
        gated_client.delete("/api/spaces/audit-denied-actions")
        gated_client.post("/api/spaces/audit-denied-actions/generate-overview")

    entries = entries_for(svc.kb_manager.s3_client, "audit-denied-actions")
    assert [entry["action"] for entry in entries] == ["space.delete", "space.overview"]


def test_missing_space_on_a_write_is_audited_as_denied(svc, gated_client):
    with patch("src.api.gates.current_auth_context"):
        response = gated_client.post("/api/spaces/audit-no-such-space/refresh")

    assert response.status_code == 401
    (entry,) = entries_for(svc.kb_manager.s3_client, "audit-no-such-space")
    assert (entry["outcome"], entry["detail"]) == ("denied", {"reason": "read_denied"})


def test_a_denial_is_still_refused_when_its_entry_cannot_be_written(svc, gated_client, monkeypatch):
    _seed_space(svc, "audit-denied-store-down")

    def unreachable(*args, **kwargs):
        raise ConditionalStoreError("bucket unreachable")

    monkeypatch.setattr(svc.audit._store, "put", unreachable)
    with (
        patch("src.api.gates.current_auth_context"),
        patch("src.api.gates.repo_access.can_write", side_effect=WriteDenied()),
    ):
        response = gated_client.post("/api/spaces/audit-denied-store-down/refresh")

    assert response.status_code == 403


def test_every_gate_write_route_has_an_audit_action():
    from fastapi.routing import APIRoute, iter_route_contexts

    from src.api.gates import ROUTE_ACTIONS
    from src.api.routers import register_routers

    app = FastAPI()
    register_routers(app)

    def uses_gate_write(dependant) -> bool:
        return any(
            sub.call is gate_write or uses_gate_write(sub) for sub in dependant.dependencies
        )

    guarded = {
        route.original_route.name
        for route in iter_route_contexts(app.routes)
        if isinstance(route.original_route, APIRoute) and uses_gate_write(route.original_route.dependant)
    }

    assert guarded and guarded <= set(ROUTE_ACTIONS)
