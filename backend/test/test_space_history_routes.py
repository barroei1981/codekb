"""GET /api/spaces/{id}/trend (FR-31, LLD-61): read rights, deleted spaces and missing spaces."""

import asyncio
from contextlib import ExitStack
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.app import authz_exception_handler
from src.api.routes import spaces
from src.authz.errors import AuthzError, ReadDenied
from test import refresh_characterization_support as support
from test.refresh_characterization_support import TREE_V1, create_space_at

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)


def client() -> TestClient:
    app = FastAPI()
    app.include_router(spaces.router, prefix="/api/spaces")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    return TestClient(app, raise_server_exceptions=False)


def signed_in_with_authorization(*, authorization_on: bool) -> ExitStack:
    stack = ExitStack()
    stack.enter_context(patch.object(auth_mod, "_REQUIRE_AUTH", False))
    stack.enter_context(patch("src.api.gates.require_authorization", return_value=authorization_on))
    stack.enter_context(
        patch("src.authz.repo_access.require_authorization", return_value=authorization_on)
    )
    return stack


def test_trend_lists_the_points_of_a_readable_space(service, git_remote):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)

    with signed_in_with_authorization(authorization_on=True):
        response = client().get(f"/api/spaces/{space_id}/trend")

    assert response.status_code == 200
    [point] = response.json()
    assert point["run_kind"] == "analysis"
    assert point["files"] == len(TREE_V1)


def test_trend_refused_after_delete(service, git_remote):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    with signed_in_with_authorization(authorization_on=True):
        assert client().get(f"/api/spaces/{space_id}/trend").status_code == 200

        asyncio.run(service.delete_space(space_id))
        response = client().get(f"/api/spaces/{space_id}/trend")

    assert response.status_code == 401
    assert response.json()["error"] == "read_denied"
    assert service.history.points(space_id, limit=10) == []


def test_trend_requires_read(service, git_remote):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)

    with (
        signed_in_with_authorization(authorization_on=True),
        patch("src.authz.repo_access.can_read", side_effect=ReadDenied()),
    ):
        response = client().get(f"/api/spaces/{space_id}/trend")

    assert response.status_code == 401
    assert response.json()["error"] == "read_denied"


def test_trend_of_an_absent_space_is_not_found_when_authorization_is_off(service):
    with signed_in_with_authorization(authorization_on=False):
        response = client().get("/api/spaces/no-such-space/trend")

    assert response.status_code == 404
    assert response.json() == {"detail": "Space not found: no-such-space"}


def test_trend_returns_at_most_the_configured_newest_points(service, git_remote):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)

    with (
        signed_in_with_authorization(authorization_on=False),
        patch("src.api.routes.space_history.get_positive_int", return_value=1) as limit,
    ):
        response = client().get(f"/api/spaces/{space_id}/trend")

    limit.assert_called_once_with("history.max_points")
    assert len(response.json()) == 1


def test_the_application_serves_the_trend_route():
    from src.api.app import app

    assert "/api/spaces/{space_id}/trend" in app.app.openapi()["paths"]
