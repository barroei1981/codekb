"""The estimate endpoints: POST starts the job, GET reads the IFACE-7 body, DELETE cancels."""

import time
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from test.config_reload_support import set_env_and_reload_config
import src.api.auth as auth_mod
import src.api.routes.estimates as estimate_routes
from src.api.app import authz_exception_handler, pipeline_capacity_exception_handler
from src.api.auth import UserIdentity
from src.authz.errors import AuthzError, RepoReadDenied
from src.service.errors import PipelineCapacityError
from src.service.pipeline_pool import PipelinePool, pipeline_pool
from test import refresh_characterization_support as support
from test.refresh_characterization_support import BUCKET, GIT_URL, TREE_V1
from test.test_estimates_service import archive_of, no_estimate_objects_between_tests  # noqa: F401

service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)

IFACE_7_FIELDS = {
    "files",
    "estimated_input_tokens",
    "estimated_output_tokens",
    "estimated_cost",
    "currency",
    "estimated_seconds",
    "assumptions",
    "model_id",
}
PYTHON_TREE = {path: text for path, text in TREE_V1.items() if path.endswith(".py")}
WAIT_TIMEOUT_SECONDS = 30
POLL_INTERVAL_SECONDS = 0.05


def build_app() -> FastAPI:
    app = FastAPI()
    app.include_router(estimate_routes.router, prefix="/api/spaces")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    app.add_exception_handler(PipelineCapacityError, pipeline_capacity_exception_handler)
    return app


@pytest.fixture(autouse=True)
def repository_is_readable(monkeypatch):
    """The real gate classifies the repository with a call to its provider, which a fake host cannot answer."""
    monkeypatch.setattr(estimate_routes, "gate_repo_read", lambda request, git_url: None)


@pytest.fixture
def client(service):
    with patch.object(auth_mod, "_REQUIRE_AUTH", False):
        with TestClient(build_app(), raise_server_exceptions=False) as test_client:
            yield test_client


def act_as(monkeypatch, sub: str | None) -> None:
    monkeypatch.setattr(
        estimate_routes,
        "require_current_user",
        lambda request: UserIdentity(email=f"{sub}@example.com", sub=sub),
    )


def read_until_finished(client: TestClient, estimate_id: str) -> dict:
    deadline = time.monotonic() + WAIT_TIMEOUT_SECONDS
    while True:
        answer = client.get(f"/api/spaces/estimates/{estimate_id}")
        assert answer.status_code == 200, answer.text
        if answer.json()["state"] != "running":
            break
        assert time.monotonic() < deadline, answer.text
        time.sleep(POLL_INTERVAL_SECONDS)
    while pipeline_pool().in_use and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL_SECONDS)
    return answer.json()


def test_post_returns_202_and_get_returns_iface7_body(client, git_remote):
    git_remote.commit(PYTHON_TREE, "first version")

    started = client.post("/api/spaces/estimate", json={"git_url": GIT_URL, "branch": "main"})

    assert started.status_code == 202, started.text
    body = started.json()
    assert set(body) == {"estimate_id", "state"}
    assert body["state"] == "running"
    finished = read_until_finished(client, body["estimate_id"])
    assert finished["state"] == "succeeded"
    assert finished["error"] is None
    assert set(finished["result"]) == IFACE_7_FIELDS
    assert finished["result"]["files"] == 3


def test_get_foreign_estimate_404(client, git_remote, monkeypatch):
    git_remote.commit(PYTHON_TREE, "first version")
    act_as(monkeypatch, "owner-sub")
    estimate_id = client.post("/api/spaces/estimate", json={"git_url": GIT_URL}).json()[
        "estimate_id"
    ]
    read_until_finished(client, estimate_id)

    act_as(monkeypatch, "stranger-sub")
    foreign = client.get(f"/api/spaces/estimates/{estimate_id}")
    missing = client.get(f"/api/spaces/estimates/{'0' * 32}")

    assert foreign.status_code == 404
    assert foreign.json() == missing.json()


def test_a_caller_without_a_verified_identity_is_refused(client, monkeypatch):
    act_as(monkeypatch, None)

    refused = client.post("/api/spaces/estimate", json={"git_url": GIT_URL})

    assert refused.status_code == 403


def test_repo_gate_applies(client, git_remote, monkeypatch):
    git_remote.commit(PYTHON_TREE, "first version")
    gated_urls: list[str] = []

    def refuse(request, git_url):
        gated_urls.append(git_url)
        raise RepoReadDenied()

    monkeypatch.setattr(estimate_routes, "gate_repo_read", refuse)

    refused = client.post("/api/spaces/estimate", json={"git_url": GIT_URL})

    assert refused.status_code == 403
    assert refused.json()["error"] == "repo_read_denied"
    assert gated_urls == [GIT_URL]
    assert pipeline_pool().in_use == 0


def test_pool_full_429(client, git_remote, monkeypatch):
    git_remote.commit(PYTHON_TREE, "first version")
    full_pool = PipelinePool(1)
    monkeypatch.setattr("src.service.estimates.pipeline_pool", lambda: full_pool)

    with full_pool.reserve("analysis", "busy"):
        refused = client.post("/api/spaces/estimate", json={"git_url": GIT_URL})

    assert refused.status_code == 429
    assert refused.headers["Retry-After"]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"branch": "main"},
        {"git_url": GIT_URL, "estimate_id": "a" * 32},
    ],
)
def test_exactly_one_of_git_url_and_estimate_id_is_required(client, body):
    assert client.post("/api/spaces/estimate", json=body).status_code == 422


def test_a_url_the_service_refuses_is_a_400(client, monkeypatch):
    set_env_and_reload_config(monkeypatch, "CODEKB_ALLOWED_GIT_HOSTS", "git.example.test")

    refused = client.post(
        "/api/spaces/estimate", json={"git_url": "https://elsewhere.example.org/a/b.git"}
    )

    assert refused.status_code == 400


def test_an_uploaded_archive_is_estimated_through_the_three_calls(client, service):
    handed_out = client.post("/api/spaces/estimate/upload-url")
    assert handed_out.status_code == 200
    estimate_id = handed_out.json()["estimate_id"]
    assert set(handed_out.json()) == {"estimate_id", "upload_url", "expires_in"}
    service.kb_manager.s3_client.put_object(
        Bucket=BUCKET, Key=f"estimates/{estimate_id}/source.zip", Body=archive_of(PYTHON_TREE)
    )

    started = client.post("/api/spaces/estimate", json={"estimate_id": estimate_id})

    assert (started.status_code, started.json()) == (
        202,
        {"estimate_id": estimate_id, "state": "running"},
    )
    assert read_until_finished(client, estimate_id)["result"]["files"] == 3


def test_an_upload_estimate_of_another_caller_is_a_404(client, service, monkeypatch):
    act_as(monkeypatch, "owner-sub")
    estimate_id = client.post("/api/spaces/estimate/upload-url").json()["estimate_id"]

    act_as(monkeypatch, "stranger-sub")
    refused = client.post("/api/spaces/estimate", json={"estimate_id": estimate_id})

    assert refused.status_code == 404


def test_the_upload_url_is_refused_when_zip_upload_is_disabled(client, monkeypatch):
    monkeypatch.setattr(estimate_routes, "zip_upload_enabled", lambda: False)

    refused = client.post("/api/spaces/estimate/upload-url")

    assert refused.status_code == 403


def test_delete_cancels_and_is_idempotent(client, service, monkeypatch):
    act_as(monkeypatch, "owner-sub")
    estimate_id = client.post("/api/spaces/estimate/upload-url").json()["estimate_id"]

    first = client.delete(f"/api/spaces/estimates/{estimate_id}")
    again = client.delete(f"/api/spaces/estimates/{estimate_id}")
    never_existed = client.delete(f"/api/spaces/estimates/{'1' * 32}")

    assert [first.status_code, again.status_code, never_existed.status_code] == [204, 204, 204]
    assert client.get(f"/api/spaces/estimates/{estimate_id}").status_code == 404


def test_delete_by_another_caller_changes_nothing(client, service, monkeypatch):
    act_as(monkeypatch, "owner-sub")
    estimate_id = client.post("/api/spaces/estimate/upload-url").json()["estimate_id"]

    act_as(monkeypatch, "stranger-sub")
    assert client.delete(f"/api/spaces/estimates/{estimate_id}").status_code == 204

    act_as(monkeypatch, "owner-sub")
    assert client.get(f"/api/spaces/estimates/{estimate_id}").json()["state"] == "awaiting_upload"
