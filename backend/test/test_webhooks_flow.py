"""A signed push through the receiver to a real refresh, and a follow-up started by a real release."""

import pytest
from starlette.testclient import TestClient

from src.gitcreds import envelope
from src.service.webhooks import webhooks_of
from test import refresh_characterization_support as support
from test.audit_support import wait_for_entries
from test.refresh_characterization_support import (
    TREE_V1,
    create_space_at,
    read_status,
    wait_for_ready,
)
from test.test_git_credentials import FakeKMS
from test.test_webhooks import PUSH_TO_MAIN, delivery, push, receiver_app

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)


@pytest.fixture
def space_with_webhook(service, git_remote, monkeypatch):
    """A READY space built from the local remote, with a webhook secret; returns (space_id, secret)."""
    fake_kms = FakeKMS()
    monkeypatch.setattr(envelope, "kms_client", lambda: fake_kms)
    monkeypatch.setattr(
        "src.service.webhooks.get_config",
        lambda key, default=None: fake_kms.key_arn if key == "gitcreds.kms_key_arn" else default,
    )
    monkeypatch.setattr("src.service.webhooks.get_provider", lambda git_url: "github")
    monkeypatch.setattr("src.service.space_runs.build_git_env", lambda url, sub: {})
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    return space_id, webhooks_of(service).rotate(space_id, "owner@example.com").secret


def refresh_outcomes(entries: list[dict]) -> list[str]:
    return [e["outcome"] for e in entries if e["action"] == "space.webhook.refresh"]


def test_a_signed_push_runs_a_refresh_to_ready_as_the_webhook(service, space_with_webhook):
    space_id, secret = space_with_webhook
    with TestClient(receiver_app()) as client:
        response = push(
            client, "github", space_id, **delivery("github", secret, PUSH_TO_MAIN["github"])
        )

    assert response.status_code == 202
    assert response.json() == {"result": "started"}
    entries = wait_for_entries(
        service.kb_manager.s3_client,
        space_id,
        lambda found: refresh_outcomes(found) == ["allowed", "succeeded"],
    )
    assert {e["actor"]["subject"] for e in entries} == {"webhook:github"}
    assert wait_for_ready(service, space_id)["status"] == "READY"
    assert read_status(service, space_id)["refresh_actor"] == "webhook"


def test_pushes_during_a_run_end_in_one_refresh_started_by_the_release(service, space_with_webhook):
    space_id, secret = space_with_webhook
    service.space_lock.follow_up_starter = webhooks_of(service).start_follow_up
    running = service.space_lock.acquire(space_id, "refresh")
    with TestClient(receiver_app()) as client:
        queued = [
            push(client, "github", space_id, **delivery("github", secret, PUSH_TO_MAIN["github"]))
            for _ in range(3)
        ]

    assert [response.json() for response in queued] == [{"result": "queued"}] * 3
    assert "refresh_actor" not in read_status(service, space_id)

    service.space_lock.release(running)

    entries = wait_for_entries(
        service.kb_manager.s3_client,
        space_id,
        lambda found: refresh_outcomes(found).count("succeeded") == 4,
    )
    follow_ups = [e for e in entries if (e["detail"] or {}).get("follow_up")]
    assert [e["outcome"] for e in follow_ups] == ["allowed"]
    assert read_status(service, space_id)["refresh_actor"] == "webhook"
    assert service.space_lock.peek(space_id) is None
