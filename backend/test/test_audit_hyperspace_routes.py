"""Audit entries written around the hyperspace routes and their owner and member denials."""

import json
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.app import authz_exception_handler
from src.api.routes import hyperspaces
from src.authz.errors import AuthzError, HyperspaceAccessDenied
from src.service.codekb_service import CodeKBService
from test.audit_support import entries_for, wait_for_entries

LOCAL_DEV = {"subject": "local-dev", "auth_mode": "local_dev"}


def _outcomes(entries: list[dict]) -> list[str]:
    return [entry["outcome"] for entry in entries]


def _seed_ready_space(svc: CodeKBService, space_id: str) -> None:
    svc.kb_manager.s3_client.put_object(
        Bucket=svc.kb_manager._get_s3_bucket(),
        Key=f"spaces/{space_id}/status.json",
        Body=json.dumps({"space_id": space_id, "status": "READY"}).encode("utf-8"),
        ContentType="application/json",
    )


@pytest.fixture
def svc() -> CodeKBService:
    return CodeKBService.instance()


@pytest.fixture
def members(svc) -> list[str]:
    member_ids = [f"audit-hs-member-{uuid4().hex[:8]}" for _ in range(2)]
    for member_id in member_ids:
        _seed_ready_space(svc, member_id)
    return member_ids


@pytest.fixture
def hyperspace_id(svc, members) -> str:
    return svc.create_hyperspace(
        f"audit hs {uuid4().hex[:8]}", members, created_by="owner@x", created_by_sub="owner-sub"
    )["hyperspace_id"]


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(hyperspaces.router, prefix="/api/hyperspaces")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    with (
        patch.object(auth_mod, "_REQUIRE_AUTH", False),
        patch("src.api.routes.hyperspaces.require_authorization", return_value=False),
    ):
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client


@pytest.fixture
def authorization_on():
    with (
        patch("src.api.routes.hyperspaces.require_authorization", return_value=True),
        patch("src.api.routes.hyperspaces.current_auth_context"),
    ):
        yield


def test_create_hyperspace_writes_allowed_and_succeeded_naming_the_new_hyperspace(
    svc, client, members
):
    name = f"audit created {uuid4().hex[:8]}"

    response = client.post("/api/hyperspaces", json={"name": name, "space_ids": members})

    assert response.status_code == 201, response.text
    created_id = response.json()["hyperspace_id"]
    (completed,) = entries_for(svc.kb_manager.s3_client, created_id)
    assert (completed["action"], completed["outcome"]) == ("hyperspace.create", "succeeded")
    assert completed["actor"] == LOCAL_DEV
    assert completed["object"] == {"type": "hyperspace", "id": created_id}


def test_create_hyperspace_with_an_unknown_member_writes_a_failed_entry(svc, client):
    missing = f"audit-hs-missing-{uuid4().hex[:8]}"

    response = client.post(
        "/api/hyperspaces", json={"name": f"audit bad {uuid4().hex[:8]}", "space_ids": [missing]}
    )

    assert response.status_code == 404
    failed = [
        entry
        for entry in entries_for(svc.kb_manager.s3_client, "new")
        if entry["action"] == "hyperspace.create"
        and missing in str(entry["detail"])
    ]
    assert _outcomes(failed) == ["failed"]


def test_update_hyperspace_writes_allowed_and_succeeded_entries(
    svc, client, hyperspace_id, members
):
    assert (
        client.put(f"/api/hyperspaces/{hyperspace_id}", json={"space_ids": members[:1]}).status_code
        == 200
    )

    entries = entries_for(svc.kb_manager.s3_client, hyperspace_id)

    assert [(entry["action"], entry["outcome"]) for entry in entries] == [
        ("hyperspace.update", "allowed"),
        ("hyperspace.update", "succeeded"),
    ]


def test_hyperspace_update_denied_is_audited(svc, client, hyperspace_id, members, authorization_on):
    with patch("src.api.routes.hyperspaces.repo_access.is_space_owner", return_value=False):
        response = client.put(f"/api/hyperspaces/{hyperspace_id}", json={"space_ids": members[:1]})

    assert response.status_code == 403
    (entry,) = entries_for(svc.kb_manager.s3_client, hyperspace_id)
    assert (entry["action"], entry["outcome"]) == ("hyperspace.update", "denied")
    assert entry["detail"] == {"reason": "write_denied"}
    assert svc.get_hyperspace(hyperspace_id)["space_ids"] == members


def test_delete_hyperspace_writes_allowed_and_succeeded_entries(svc, client, hyperspace_id):
    assert client.delete(f"/api/hyperspaces/{hyperspace_id}").status_code == 200

    entries = entries_for(svc.kb_manager.s3_client, hyperspace_id)

    assert [(entry["action"], entry["outcome"]) for entry in entries] == [
        ("hyperspace.delete", "allowed"),
        ("hyperspace.delete", "succeeded"),
    ]
    assert svc.read_hyperspace_config(hyperspace_id) is None


def test_hyperspace_delete_denied_is_audited_and_deletes_nothing(
    svc, client, hyperspace_id, authorization_on
):
    with patch("src.api.routes.hyperspaces.repo_access.is_space_owner", return_value=False):
        response = client.delete(f"/api/hyperspaces/{hyperspace_id}")

    assert response.status_code == 403
    (entry,) = entries_for(svc.kb_manager.s3_client, hyperspace_id)
    assert (entry["action"], entry["outcome"]) == ("hyperspace.delete", "denied")
    assert svc.read_hyperspace_config(hyperspace_id) is not None


def test_overview_generation_writes_its_completion_when_the_job_ends(
    svc, client, hyperspace_id, monkeypatch
):
    monkeypatch.setattr("src.api.routes.hyperspaces.overview_generation_enabled", lambda: True)

    def failing_overview(target_id):
        svc._write_hyperspace(
            {**svc.read_hyperspace_config(target_id), "overview_status": "failed",
             "overview_error": "model unavailable"}
        )  # fmt: skip

    monkeypatch.setattr(svc, "_run_hyperspace_overview", failing_overview)

    assert client.post(f"/api/hyperspaces/{hyperspace_id}/generate-overview").status_code == 202

    entries = wait_for_entries(
        svc.kb_manager.s3_client, hyperspace_id, lambda found: len(found) == 2
    )
    assert [(entry["action"], entry["outcome"]) for entry in entries] == [
        ("hyperspace.overview", "allowed"),
        ("hyperspace.overview", "failed"),
    ]
    assert entries[1]["detail"] == {"error": "model unavailable"}


def test_overview_generation_refused_for_member_access_is_audited(
    svc, client, hyperspace_id, authorization_on, monkeypatch
):
    monkeypatch.setattr("src.api.routes.hyperspaces.overview_generation_enabled", lambda: True)
    denial = HyperspaceAccessDenied("no write on a member", ["member"])

    with patch("src.api.routes.hyperspaces._gate_members", side_effect=denial):
        response = client.post(f"/api/hyperspaces/{hyperspace_id}/generate-overview")

    assert response.status_code == 403
    (entry,) = entries_for(svc.kb_manager.s3_client, hyperspace_id)
    assert (entry["action"], entry["outcome"]) == ("hyperspace.overview", "denied")
    assert entry["detail"] == {"reason": "hyperspace_access_denied"}


def test_hyperspace_change_is_refused_with_503_when_the_audit_store_is_down(
    svc, client, hyperspace_id
):
    from src.persistence.conditional_store import ConditionalStoreError

    def unreachable(*args, **kwargs):
        raise ConditionalStoreError("bucket unreachable")

    with patch.object(svc.audit._store, "put", unreachable):
        response = client.delete(f"/api/hyperspaces/{hyperspace_id}")

    assert response.status_code == 503
    assert svc.read_hyperspace_config(hyperspace_id) is not None
