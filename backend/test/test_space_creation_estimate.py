"""A space created with the id of its estimate records that estimate beside the actual usage."""

import logging
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.routes import analysis, spaces

from src.service.errors import PipelineCapacityError, ServiceError
from src.service.estimates import estimates_of
from src.service.pipeline_pool import PipelinePool, pipeline_pool
from test import refresh_characterization_support as support
from test.refresh_characterization_support import BUCKET, GIT_URL, read_status, wait_for_ready
from test.test_estimates_service import (
    PYTHON_TREE,
    archive_of,
    no_estimate_objects_between_tests,  # noqa: F401
    stage_archive,
    stored_keys,
    wait_for_end,
)

OWNER = "owner-sub"
STRANGER = "stranger-sub"

service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)
isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)


@pytest.fixture
def estimates(service):
    return estimates_of(service)


def finished_estimate(estimates, git_remote, owner: str = OWNER) -> str:
    git_remote.commit(PYTHON_TREE, "first version")
    estimate_id = estimates.start_git(GIT_URL, "main", owner, None)["estimate_id"]
    assert wait_for_end(estimates, estimate_id, owner)["state"] == "succeeded"
    return estimate_id


def start_with_estimate(service, estimate_id: str, actor_sub: str = OWNER) -> dict:
    return service.start_analysis(
        GIT_URL,
        branch="main",
        summarize=True,
        visibility="public",
        actor_sub=actor_sub,
        estimate_id=estimate_id,
    )


def test_estimate_copied_to_status_and_actual_usage_beside_it(service, estimates, git_remote):
    estimate_id = finished_estimate(estimates, git_remote)
    estimate = estimates.get(estimate_id, OWNER)

    started = start_with_estimate(service, estimate_id)
    status = wait_for_ready(service, started["space_id"])

    assert status["estimate"]["estimate_id"] == estimate_id
    assert status["estimate"]["result"] == estimate["result"]
    assert status["estimate"]["created_at"]
    assert set(status["estimate"]) == {"estimate_id", "created_at", "result"}
    assert status["token_usage"]["space_creation"]
    assert read_status(service, started["space_id"])["estimate"] == status["estimate"]


def test_the_estimate_is_consumed_by_the_creation(service, estimates, git_remote):
    estimate_id = finished_estimate(estimates, git_remote)

    started = start_with_estimate(service, estimate_id)
    wait_for_ready(service, started["space_id"])

    assert estimates.get(estimate_id, OWNER) is None
    assert stored_keys(service) == set()


def test_a_space_created_without_an_estimate_has_no_estimate_field(service, git_remote):
    git_remote.commit(PYTHON_TREE, "first version")

    started = service.start_analysis(GIT_URL, branch="main", summarize=True, visibility="public")
    status = wait_for_ready(service, started["space_id"])

    assert "estimate" not in status
    assert "estimate" not in read_status(service, started["space_id"])


def change_record(service, estimate_id: str, **changes) -> None:
    store = estimates_of(service)._store
    key = f"estimates/{estimate_id}.json"
    store.put_json(key, {**store.read_json(key)[0], **changes})


@pytest.mark.parametrize(
    ("reason", "actor_sub", "changes"),
    [
        ("another caller's", STRANGER, {}),
        ("expired", OWNER, {"expires_at": "2026-01-01T00:00:00+00:00"}),
        ("not finished", OWNER, {"state": "running"}),
    ],
)
def test_an_estimate_that_cannot_be_used_does_not_fail_the_create(
    service, estimates, git_remote, caplog, reason, actor_sub, changes
):
    estimate_id = finished_estimate(estimates, git_remote)
    change_record(service, estimate_id, **changes)

    with caplog.at_level(logging.INFO):
        started = start_with_estimate(service, estimate_id, actor_sub)
    status = wait_for_ready(service, started["space_id"])

    assert "estimate" not in status
    assert "estimate not used" in caplog.text
    assert f"estimates/{estimate_id}.json" in stored_keys(service)


def test_an_unknown_estimate_id_does_not_fail_the_create(service, git_remote, caplog):
    git_remote.commit(PYTHON_TREE, "first version")

    with caplog.at_level(logging.INFO):
        started = start_with_estimate(service, "f" * 32)
    status = wait_for_ready(service, started["space_id"])

    assert "estimate" not in status
    assert "estimate not used" in caplog.text


def test_a_full_pool_keeps_the_estimate_for_the_next_try(
    service, estimates, git_remote, monkeypatch
):
    estimate_id = finished_estimate(estimates, git_remote)
    full_pool = PipelinePool(1)
    monkeypatch.setattr("src.service.space_runs.pipeline_pool", lambda: full_pool)

    with full_pool.reserve("analysis", "busy"):
        with pytest.raises(PipelineCapacityError):
            start_with_estimate(service, estimate_id)

    assert estimates.get(estimate_id, OWNER)["state"] == "succeeded"


def test_an_uploaded_archive_is_copied_into_the_upload_slot_without_a_browser_upload(
    service, estimates
):
    upload = estimates.upload_url(OWNER)
    estimate_id = upload["estimate_id"]
    stage_archive(service, estimate_id, archive_of(PYTHON_TREE))
    estimates.start_upload(estimate_id, OWNER)
    estimate = wait_for_end(estimates, estimate_id)
    space = service.generate_upload_url(
        "Estimated Upload", created_by="o@example.com", actor_sub=OWNER
    )

    started = service.start_upload_analysis(
        space_id=space["space_id"],
        space_name="Estimated Upload",
        summarize=True,
        actor_sub=OWNER,
        estimate_id=estimate_id,
    )
    status = wait_for_ready(service, started["space_id"])

    assert status["estimate"]["result"] == estimate["result"]
    assert status["estimate"]["estimate_id"] == estimate_id
    assert status["component_count"] > 0
    assert stored_keys(service) == set()


def test_the_archive_is_copied_with_a_server_side_copy(service, estimates):
    estimate_id = estimates.upload_url(OWNER)["estimate_id"]
    stage_archive(service, estimate_id, archive_of(PYTHON_TREE))
    estimates.start_upload(estimate_id, OWNER)
    wait_for_end(estimates, estimate_id)
    space = service.generate_upload_url("Copied Upload", actor_sub=OWNER)
    s3_client = service.kb_manager.s3_client

    with (
        patch.object(s3_client, "copy_object", wraps=s3_client.copy_object) as copy_object,
        patch.object(service, "_run_pipeline"),
    ):
        service.start_upload_analysis(
            space_id=space["space_id"],
            space_name="Copied Upload",
            actor_sub=OWNER,
            estimate_id=estimate_id,
        )

    copy_object.assert_called_once()
    assert copy_object.call_args.kwargs["Key"] == f"uploads/{space['space_id']}/source.zip"
    assert (
        copy_object.call_args.kwargs["CopySource"]["Key"] == f"estimates/{estimate_id}/source.zip"
    )


def test_a_foreign_estimate_does_not_put_its_archive_into_the_upload_slot(service, estimates):
    estimate_id = estimates.upload_url(OWNER)["estimate_id"]
    stage_archive(service, estimate_id, archive_of(PYTHON_TREE))
    estimates.start_upload(estimate_id, OWNER)
    wait_for_end(estimates, estimate_id)
    space = service.generate_upload_url("Stolen Upload", actor_sub=STRANGER)

    with pytest.raises(ServiceError, match="Upload not found"):
        service.start_upload_analysis(
            space_id=space["space_id"],
            space_name="Stolen Upload",
            actor_sub=STRANGER,
            estimate_id=estimate_id,
        )

    assert f"estimates/{estimate_id}/source.zip" in stored_keys(service)
    assert (
        service.kb_manager.s3_client.list_objects_v2(
            Bucket=BUCKET, Prefix=f"uploads/{space['space_id']}/"
        ).get("Contents")
        is None
    )


def test_a_git_estimate_is_not_an_upload_source(service, estimates, git_remote):
    estimate_id = finished_estimate(estimates, git_remote)
    space = service.generate_upload_url("Wrong Source", actor_sub=OWNER)
    s3_client = service.kb_manager.s3_client

    with patch.object(s3_client, "copy_object", wraps=s3_client.copy_object) as copy_object:
        with pytest.raises(ServiceError, match="Upload not found"):
            service.start_upload_analysis(
                space_id=space["space_id"],
                space_name="Wrong Source",
                actor_sub=OWNER,
                estimate_id=estimate_id,
            )

    copy_object.assert_not_called()
    assert pipeline_pool().in_use == 0


def test_a_refresh_keeps_the_estimate_of_the_space(
    service, estimates, git_remote, mock_s3vectors, caplog
):
    estimate_id = finished_estimate(estimates, git_remote)
    space_id = start_with_estimate(service, estimate_id)["space_id"]
    wait_for_ready(service, space_id)
    recorded = read_status(service, space_id)["estimate"]
    git_remote.commit(support.TREE_V2_CHANGES, "second version")

    prior_status = support.open_refresh_run(service, space_id)
    support.run_refresh(service, space_id, prior_status, mock_s3vectors, caplog)

    after_refresh = read_status(service, space_id)
    assert after_refresh["status"] == "READY"
    assert "space_refresh" in after_refresh["token_usage"]
    assert after_refresh["estimate"] == recorded


@pytest.fixture
def route_client(service, monkeypatch):
    monkeypatch.setattr("src.api.routes.spaces.gate_repo_read", lambda request, git_url: None)
    monkeypatch.setattr("src.api.routes.spaces.zip_upload_enabled", lambda: True)
    app = FastAPI()
    app.include_router(spaces.router, prefix="/api/spaces")
    app.include_router(analysis.router, prefix="/api/spaces")
    app.dependency_overrides[analysis.gate_read] = lambda: None
    with patch.object(auth_mod, "_REQUIRE_AUTH", False):
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client


def test_the_create_route_hands_the_estimate_id_to_the_service(service, route_client, monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(
        service, "start_analysis", lambda **kwargs: calls.append(kwargs) or {"space_id": "s"}
    )

    created = route_client.post("/api/spaces", json={"git_url": GIT_URL, "estimate_id": "a" * 32})
    without = route_client.post("/api/spaces", json={"git_url": GIT_URL})

    assert (created.status_code, without.status_code) == (201, 201)
    assert [call["estimate_id"] for call in calls] == ["a" * 32, None]
    assert calls[0]["actor_sub"] == "local-dev"


def test_the_upload_start_route_hands_the_estimate_id_to_the_service(
    service, route_client, monkeypatch
):
    calls: list[dict] = []
    monkeypatch.setattr(
        service, "start_upload_analysis", lambda **kwargs: calls.append(kwargs) or {"space_id": "s"}
    )

    started = route_client.post(
        "/api/spaces/upload",
        json={"space_id": "space-1", "space_name": "Upload", "estimate_id": "b" * 32},
    )

    assert started.status_code == 201
    assert calls[0]["estimate_id"] == "b" * 32


def test_the_status_route_shows_the_estimate_beside_the_token_usage(
    service, estimates, git_remote, route_client
):
    estimate_id = finished_estimate(estimates, git_remote, owner="local-dev")
    started = start_with_estimate(service, estimate_id, "local-dev")
    wait_for_ready(service, started["space_id"])

    body = route_client.get(f"/api/spaces/{started['space_id']}/status").json()

    assert body["estimate"]["estimate_id"] == estimate_id
    assert body["estimate"]["result"]["estimated_output_tokens"] > 0
    assert body["token_usage"]["space_creation"]
