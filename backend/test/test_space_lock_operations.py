"""Space-changing operations take the space lock: a second one is refused with 409 space_busy."""

import asyncio
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.gates import gate_read, gate_write
from src.api.routes import analysis, spaces
from src.core.models import Component, ComponentType, KnowledgeBase
from src.persistence.conditional_store import ConditionalStoreError
from src.persistence.knowledge_base_manager import KnowledgeBaseManager
from src.service.codekb_service import CodeKBService, SpaceBusyError
from src.service.space_lock import SpaceLock

GIT_URL = "https://example.com/r.git"


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


def _seed_ready_space(svc: CodeKBService, space_id: str) -> None:
    svc.kb_manager.s3_client.put_object(
        Bucket=svc.kb_manager._get_s3_bucket(),
        Key=f"spaces/{space_id}/status.json",
        Body=json.dumps(
            {"space_id": space_id, "status": "READY", "git_url": GIT_URL, "git_commit_hash": "old"}
        ).encode("utf-8"),
        ContentType="application/json",
    )


def _wait_until(predicate, timeout=5.0) -> bool:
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


@pytest.fixture
def client(svc):
    app = FastAPI()
    app.include_router(spaces.router, prefix="/api/spaces")
    app.include_router(analysis.router, prefix="/api/spaces")
    app.dependency_overrides[gate_write] = lambda: None
    app.dependency_overrides[gate_read] = lambda: None
    with patch.object(auth_mod, "_REQUIRE_AUTH", False):
        yield TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def running_refresh(svc, monkeypatch):
    """Refresh workers that block until released, so the lock stays held."""
    release = threading.Event()
    started = []

    def blocking_worker(space_id, prior_status, git_env=None):
        started.append(space_id)
        release.wait(10)

    monkeypatch.setattr(svc, "_run_refresh_pipeline", blocking_worker)
    yield started
    release.set()
    assert _wait_until(lambda: all(svc.space_lock.peek(space_id) is None for space_id in started))


def test_refresh_while_refreshing_returns_409_space_busy(svc, client, running_refresh):
    _seed_ready_space(svc, "lock-refresh-twice")

    first = client.post("/api/spaces/lock-refresh-twice/refresh")
    second = client.post("/api/spaces/lock-refresh-twice/refresh")

    assert first.status_code == 202, first.text
    assert second.status_code == 409, second.text
    body = second.json()
    assert body["reason"] == "space_busy"
    assert body["operation"] == "refresh"
    assert datetime.fromisoformat(body["since"]).tzinfo is not None
    assert "lock-refresh-twice" in body["detail"]


def test_lock_refusal_precedes_the_status_check(svc, client, running_refresh):
    _seed_ready_space(svc, "lock-before-status")
    svc.space_lock.acquire("lock-before-status", "overview")

    response = client.post("/api/spaces/lock-before-status/refresh")

    assert response.status_code == 409
    assert response.json()["operation"] == "overview"
    assert svc._read_status("lock-before-status")["status"] == "READY"
    assert running_refresh == []
    lease = svc.space_lock.peek("lock-before-status")
    assert lease is not None and lease.operation == "overview"


def test_unknown_space_is_404_without_touching_the_lock(svc, client):
    response = client.post("/api/spaces/lock-no-such-space/refresh")

    assert response.status_code == 404
    assert svc.space_lock.peek("lock-no-such-space") is None


def test_lock_released_after_refresh_ready(svc, client, monkeypatch):
    _seed_ready_space(svc, "lock-after-ready")
    monkeypatch.setattr(svc, "_run_refresh_pipeline", lambda *args, **kwargs: None)

    assert client.post("/api/spaces/lock-after-ready/refresh").status_code == 202

    assert _wait_until(lambda: svc.space_lock.peek("lock-after-ready") is None)


def test_lock_released_after_refresh_failed(svc, client, monkeypatch):
    _seed_ready_space(svc, "lock-after-failed")

    def failing_worker(*args, **kwargs):
        raise RuntimeError("pipeline crashed")

    monkeypatch.setattr(svc, "_run_refresh_pipeline", failing_worker)

    assert client.post("/api/spaces/lock-after-failed/refresh").status_code == 202

    assert _wait_until(lambda: svc.space_lock.peek("lock-after-failed") is None)


def test_lock_released_when_the_claim_is_refused_before_the_job_starts(svc, client):
    svc.kb_manager.s3_client.put_object(
        Bucket=svc.kb_manager._get_s3_bucket(),
        Key="spaces/lock-not-ready/status.json",
        Body=json.dumps({"status": "FAILED", "git_url": GIT_URL}).encode("utf-8"),
        ContentType="application/json",
    )

    response = client.post("/api/spaces/lock-not-ready/refresh")

    assert response.status_code == 409
    assert "reason" not in response.json()
    assert svc.space_lock.peek("lock-not-ready") is None


def test_expired_lock_allows_next_refresh(svc, client, running_refresh, monkeypatch):
    _seed_ready_space(svc, "lock-expired")
    clock = FakeClock()
    monkeypatch.setattr(
        svc,
        "space_lock",
        SpaceLock(
            svc.space_lock._store,
            lease_seconds=120,
            renew_seconds=30,
            stop_poll_seconds=5,
            clock=clock,
        ),
    )
    svc.space_lock.acquire("lock-expired", "overview")
    assert client.post("/api/spaces/lock-expired/refresh").status_code == 409

    clock.advance(121)

    assert client.post("/api/spaces/lock-expired/refresh").status_code == 202
    assert running_refresh == ["lock-expired"]


def test_two_spaces_refresh_together(svc, client, running_refresh):
    _seed_ready_space(svc, "lock-space-a")
    _seed_ready_space(svc, "lock-space-b")

    assert client.post("/api/spaces/lock-space-a/refresh").status_code == 202
    assert client.post("/api/spaces/lock-space-b/refresh").status_code == 202


def test_store_error_refuses_with_503_and_no_status_write(
    svc, client, running_refresh, monkeypatch
):
    _seed_ready_space(svc, "lock-store-down")

    def unreachable(*args, **kwargs):
        raise ConditionalStoreError("bucket unreachable")

    monkeypatch.setattr(svc.space_lock._store, "create_json", unreachable)

    response = client.post("/api/spaces/lock-store-down/refresh")

    assert response.status_code == 503
    assert "operation was not started" in response.json()["detail"]
    assert svc._read_status("lock-store-down")["status"] == "READY"
    assert running_refresh == []


def test_status_response_reports_lock_then_null(svc, client, running_refresh):
    _seed_ready_space(svc, "lock-in-status")
    assert client.get("/api/spaces/lock-in-status/status").json()["lock"] is None

    client.post("/api/spaces/lock-in-status/refresh")
    held = client.get("/api/spaces/lock-in-status/status").json()["lock"]

    assert held["operation"] == "refresh"
    assert datetime.fromisoformat(held["since"]).tzinfo is not None
    assert set(held) == {"operation", "since"}


def test_status_response_lock_is_null_when_the_lock_has_expired(svc, client):
    _seed_ready_space(svc, "lock-expired-in-status")
    long_ago = FakeClock()
    SpaceLock(
        svc.space_lock._store,
        lease_seconds=120,
        renew_seconds=30,
        stop_poll_seconds=5,
        clock=long_ago,
    ).acquire("lock-expired-in-status", "refresh")

    assert client.get("/api/spaces/lock-expired-in-status/status").json()["lock"] is None


def test_delete_while_refreshing_returns_409_space_busy(svc, client, running_refresh):
    _seed_ready_space(svc, "lock-delete-during-refresh")
    assert client.post("/api/spaces/lock-delete-during-refresh/refresh").status_code == 202

    response = client.delete("/api/spaces/lock-delete-during-refresh")

    assert response.status_code == 409, response.text
    assert response.json()["reason"] == "space_busy"
    assert response.json()["operation"] == "refresh"
    assert svc._read_status("lock-delete-during-refresh")["status"] == "REFRESHING"


def test_second_delete_while_deleting_names_the_delete(svc, client):
    _seed_ready_space(svc, "lock-delete-twice")
    svc.mark_space_deleting("lock-delete-twice")

    response = client.delete("/api/spaces/lock-delete-twice")

    assert response.status_code == 409
    assert response.json()["operation"] == "delete"
    asyncio.run(svc.delete_space("lock-delete-twice"))


def test_delete_holds_the_lock_until_the_prefix_is_gone(svc):
    _seed_ready_space(svc, "lock-delete-holds")
    svc.mark_space_deleting("lock-delete-holds")
    assert svc.space_lock.peek("lock-delete-holds").operation == "delete"

    asyncio.run(svc.delete_space("lock-delete-holds"))

    assert svc.space_lock.peek("lock-delete-holds") is None
    listing = svc.kb_manager.s3_client.list_objects_v2(
        Bucket=svc.kb_manager._get_s3_bucket(), Prefix="spaces/lock-delete-holds/"
    )
    assert listing["KeyCount"] == 0


def test_delete_without_a_prior_mark_takes_the_lock_itself(svc):
    _seed_ready_space(svc, "lock-delete-unmarked")
    svc.space_lock.acquire("lock-delete-unmarked", "refresh")

    with pytest.raises(SpaceBusyError) as refused:
        asyncio.run(svc.delete_space("lock-delete-unmarked"))

    assert refused.value.operation == "refresh"
    assert svc._read_status("lock-delete-unmarked")["status"] == "READY"


def test_a_delete_refused_for_indexing_gives_the_lock_back(svc):
    svc.kb_manager.s3_client.put_object(
        Bucket=svc.kb_manager._get_s3_bucket(),
        Key="spaces/lock-delete-indexing/status.json",
        Body=json.dumps({"space_id": "lock-delete-indexing", "status": "ANALYZING"}).encode(),
        ContentType="application/json",
    )

    with pytest.raises(SpaceBusyError) as refused:
        svc.mark_space_deleting("lock-delete-indexing")

    assert refused.value.operation is None
    assert svc.space_lock.peek("lock-delete-indexing") is None


def test_delete_store_error_answers_503_and_leaves_the_space_alone(svc, client, monkeypatch):
    _seed_ready_space(svc, "lock-delete-store-down")

    def unreachable(*args, **kwargs):
        raise ConditionalStoreError("bucket unreachable")

    monkeypatch.setattr(svc.space_lock._store, "create_json", unreachable)

    response = client.delete("/api/spaces/lock-delete-store-down")

    assert response.status_code == 503
    assert svc._read_status("lock-delete-store-down")["status"] == "READY"


def test_list_spaces_skips_lock_only_prefix(svc):
    svc.space_lock.acquire("lock-only-prefix", "settings")

    listed = [space["space_id"] for space in svc.list_spaces()]

    assert "lock-only-prefix" not in listed


def test_list_spaces_legacy_kb_without_status_still_listed(svc):
    legacy = KnowledgeBase(
        space_id="lock-legacy-kb",
        source_directory="/tmp/legacy",
        components=[
            Component(
                id="lock-legacy-kb::mod.fn",
                type=ComponentType.FUNCTION,
                file_path=Path("mod.py"),
                line_number=1,
                end_line_number=3,
                language="python",
                space_id="lock-legacy-kb",
            )
        ],
    )
    KnowledgeBaseManager().export_knowledge_base(legacy)

    entry = next(space for space in svc.list_spaces() if space["space_id"] == "lock-legacy-kb")

    assert entry["status"] == "READY"
    assert entry["authz_unresolved"] is True
