"""The insight routes: READ on the space, and only readable members of a hyperspace."""

from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.app import authz_exception_handler
from src.api.routes import insight
from src.authz.errors import AuthzError, CredentialExpired, ReadDenied
from src.service.codekb_service import SpaceNotFoundError
from src.service.insight_reachability import Unreachable
from src.service.unified_diff import DiffError

HYPERSPACE = {"hyperspace_id": "h1", "space_ids": ["open", "secret"]}


@pytest.fixture
def service():
    service = MagicMock()
    service.read_status.side_effect = lambda sid: {"space_id": sid, "visibility": "private"}
    service.read_hyperspace_config.return_value = HYPERSPACE
    service.insight.impact.return_value = {"affected": []}
    service.insight.impact_across.return_value = {"affected": []}
    with (
        patch.object(auth_mod, "_REQUIRE_AUTH", False),
        patch("src.api.gates.require_authorization", return_value=True),
        patch("src.api.routes.insight.require_authorization", return_value=True),
        patch("src.api.gates.current_auth_context", return_value=MagicMock()),
        patch("src.api.routes.insight.current_auth_context", return_value=MagicMock()),
        patch("src.service.codekb_service.CodeKBService.instance", return_value=service),
    ):
        yield service


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(insight.router, prefix="/api/spaces")
    app.include_router(insight.hyperspace_router, prefix="/api/hyperspaces")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    return TestClient(app, raise_server_exceptions=False)


def test_space_impact_requires_read(service, client):
    with patch("src.api.gates.repo_access.can_read", side_effect=ReadDenied()):
        response = client.post("/api/spaces/s1/impact", json={"components": ["x"]})

    # A read denial is a 401 here, so it never confirms that a space exists.
    assert response.status_code == 401
    service.insight.impact.assert_not_called()


def test_hyperspace_impact_omits_unreadable_member_and_counts_it(service, client):
    with patch(
        "src.api.routes.insight.repo_access.can_read_bool",
        side_effect=lambda ctx, record: record["space_id"] != "secret",
    ):
        response = client.post("/api/hyperspaces/h1/impact", json={"components": ["x"]})

    assert response.status_code == 200
    assert "secret" not in response.text
    space_ids, _, omitted = service.insight.impact_across.call_args.args
    assert (space_ids, omitted) == (["open"], 1)


def test_provider_down_fails_closed(service, client):
    with patch(
        "src.api.routes.insight.repo_access.can_read_bool",
        side_effect=CredentialExpired("github"),
    ):
        response = client.post("/api/hyperspaces/h1/impact", json={"components": ["x"]})

    assert response.status_code >= 400
    service.insight.impact_across.assert_not_called()


def test_unknown_space_and_hyperspace_are_404(service, client):
    service.insight.impact.side_effect = SpaceNotFoundError("s1")
    service.read_hyperspace_config.return_value = None
    with patch("src.api.gates.repo_access.can_read", return_value=None):
        space = client.post("/api/spaces/s1/impact", json={"components": ["x"]})
    hyperspace = client.post("/api/hyperspaces/none/impact", json={"components": ["x"]})

    assert space.json() == {"detail": "Space not found: s1"}
    assert hyperspace.json() == {"detail": "Hyperspace not found: none"}
    assert (space.status_code, hyperspace.status_code) == (404, 404)


@pytest.mark.parametrize(
    "body, status",
    [({}, 422), ({"diff": "x" * (2 * 1024 * 1024 + 1)}, 413), ({"diff": "not a diff"}, 422)],
    ids=["nothing_named", "diff_too_large", "diff_unreadable"],
)
def test_bad_requests_are_refused(service, client, body, status):
    service.insight.impact.side_effect = DiffError("No changed file was found in the diff.")
    with patch("src.api.gates.repo_access.can_read", return_value=None):
        response = client.post("/api/spaces/s1/impact", json=body)

    assert response.status_code == status


@pytest.mark.parametrize("route", ["unreachable", "test-coverage", "components/x/documents"])
def test_reachability_routes_require_read(service, client, route):
    with patch("src.api.gates.repo_access.can_read", side_effect=ReadDenied()):
        response = client.get(f"/api/spaces/s1/{route}")

    assert response.status_code == 401
    assert service.insight.method_calls == []


def test_unreachable_says_what_it_rests_on_in_headers(service, client):
    service.insight.unreachable.return_value = Unreachable(
        [{"component": "s1::a"}], True, True, ["sql"]
    )
    with patch("src.api.gates.repo_access.can_read", return_value=None):
        response = client.get("/api/spaces/s1/unreachable?limit=1")

    assert response.json() == [{"component": "s1::a"}]
    assert response.headers["X-CodeKB-Link-Basis"] == "inferred_from_source_names"
    assert response.headers["X-CodeKB-Truncated"] == "true"
    assert response.headers["X-CodeKB-Source-Unavailable"] == "true"
    assert response.headers["X-CodeKB-Not-Evaluated"] == "sql"
    service.insight.unreachable.assert_called_once_with("s1", 1)
