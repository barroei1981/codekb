"""Proposals: only to a caller who can read every member; decisions are audited."""

from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.app import app as full_app
from src.api.app import authz_exception_handler
from src.api.routes import proposals
from src.authz.errors import AuthzError, ReadDenied
from src.service.codekb_service import CodeKBService

PROPOSAL = "0123456789abcdef"
BUCKET = "codekb-knowledgebase"


@pytest.fixture(autouse=True)
def empty_bucket(mock_s3):
    """The job reads every space in the bucket, which the session's other tests share."""

    def clear():
        for page in mock_s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET):
            for entry in page.get("Contents", []):
                mock_s3.delete_object(Bucket=BUCKET, Key=entry["Key"])

    clear()
    yield
    clear()


@pytest.fixture
def service():
    service = CodeKBService.instance()
    for space_id in ("one", "two"):
        service.write_status(space_id, {"space_id": space_id, "status": "READY"})
    service.space_lock.store.put_json(
        f"proposals/{PROPOSAL}.json",
        {
            "proposal_id": PROPOSAL,
            "space_ids": ["one", "two"],
            "evidence": [{"kind": "shared_library"}],
            "state": "open",
        },
    )
    return service


@pytest.fixture
def client(service):
    app = FastAPI()
    app.include_router(proposals.router, prefix="/api/hyperspaces/proposals")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    with (
        patch.object(auth_mod, "_REQUIRE_AUTH", False),
        patch("src.api.routes.proposals.require_authorization", return_value=True),
        patch("src.api.routes.proposals.current_auth_context"),
    ):
        yield TestClient(app, raise_server_exceptions=False)


def _unreadable(space_id: str):
    def can_read(context, record):
        if record["space_id"] == space_id:
            raise ReadDenied()

    return patch("src.authz.repo_access.can_read", side_effect=can_read)


def _state(service) -> str:
    return service.space_lock.store.read_json(f"proposals/{PROPOSAL}.json")[0]["state"]


def test_proposal_hidden_when_one_member_unreadable(client):
    with _unreadable("two"):
        response = client.get("/api/hyperspaces/proposals")

    assert (response.status_code, response.json()) == (200, [])
    with patch("src.authz.repo_access.can_read"):
        assert [p["proposal_id"] for p in client.get("/api/hyperspaces/proposals").json()] == [
            PROPOSAL
        ]


@pytest.mark.parametrize("decision", ["accept", "dismiss"])
def test_a_decision_checks_read_on_every_member(service, client, decision):
    with _unreadable("two"):
        response = client.post(f"/api/hyperspaces/proposals/{PROPOSAL}/{decision}", json={})

    assert response.status_code == 403
    assert "two" not in response.text
    assert _state(service) == "open"


def test_accept_creates_hyperspace_and_audits(service, client):
    with patch("src.authz.repo_access.can_read"), patch.object(service.audit, "_write") as write:
        response = client.post(f"/api/hyperspaces/proposals/{PROPOSAL}/accept", json={})

    assert response.status_code == 201
    assert response.json()["space_ids"] == ["one", "two"]
    assert response.json()["name"] == "one + 1 more"
    written = {(call.args[1], call.args[4]) for call in write.call_args_list}
    assert ("hyperspace.proposal.accept", "succeeded") in written
    assert ("hyperspace.create", "succeeded") in written
    assert _state(service) == "accepted"


def test_double_accept_creates_nothing(service, client):
    with patch("src.authz.repo_access.can_read"):
        client.post(f"/api/hyperspaces/proposals/{PROPOSAL}/accept", json={})
        second = client.post(f"/api/hyperspaces/proposals/{PROPOSAL}/accept", json={})

    assert second.status_code == 404
    assert len(service.list_hyperspaces()) == 1


def test_a_lost_race_is_409(service, client):
    with (
        patch("src.authz.repo_access.can_read"),
        patch.object(service.space_lock.store, "replace_json", return_value=None),
    ):
        response = client.post(f"/api/hyperspaces/proposals/{PROPOSAL}/accept", json={})

    assert response.json() == {"detail": "This proposal was already decided."}
    assert response.status_code == 409 and service.list_hyperspaces() == []


def test_a_member_that_cannot_join_leaves_the_proposal_open(service, client):
    service.write_status("two", {"space_id": "two", "status": "ANALYZING"})

    with patch("src.authz.repo_access.can_read"):
        response = client.post(f"/api/hyperspaces/proposals/{PROPOSAL}/accept", json={})

    assert response.status_code == 400
    assert _state(service) == "open"


def test_dismiss(service, client):
    with patch("src.authz.repo_access.can_read"):
        response = client.post(f"/api/hyperspaces/proposals/{PROPOSAL}/dismiss")

    assert (response.status_code, _state(service)) == (204, "dismissed")


def test_an_id_that_is_no_proposal_is_404(client):
    assert client.post("/api/hyperspaces/proposals/..%2Fx/dismiss").status_code == 404
    assert client.post("/api/hyperspaces/proposals/nothing/dismiss").status_code == 404


def test_proposals_route_not_shadowed_by_hyperspace_id_route():
    paths = [route.path for route in iter_route_contexts(full_app.app.routes)]

    assert paths.index("/api/hyperspaces/proposals") < paths.index(
        "/api/hyperspaces/{hyperspace_id}"
    )
