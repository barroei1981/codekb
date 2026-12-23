"""Push webhooks: the per-space secret, its rotation, and what the routes and the log reveal."""

import hashlib
import hmac
import json
import logging
import os
import subprocess
import sys
import threading
from contextlib import asynccontextmanager
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.app import authz_exception_handler
from src.api.gates import gate_read, gate_write
from src.api.routes import analysis, webhooks
from src.authz.errors import AuthzError, WriteDenied
from src.gitcreds import envelope
from src.service.errors import PipelineCapacityError, ServiceError, SpaceBusyError
from src.service.webhook_events import PushEvent, parse_push, verify_signature
from src.service.webhooks import SECRET_PURPOSE, WebhookSecretStore, webhooks_of
from test import refresh_characterization_support as support
from test.audit_support import entries_for, wait_for_entries
from test.refresh_characterization_support import read_status, write_status
from test.test_git_credentials import FakeKMS
from test.test_route_conventions import BACKEND_DIR

service = pytest.fixture(support.get_service)

CODEKB_KEY_ARN = FakeKMS().key_arn
GITHUB_URL = "https://github.com/team/repo.git"


class CountingKMS(FakeKMS):
    def __init__(self) -> None:
        super().__init__()
        self.decrypt_calls = 0
        self.failure: ClientError | None = None
        self.decrypt_failure: ClientError | None = None

    def generate_data_key(self, KeyId, KeySpec, EncryptionContext):
        if self.failure:
            raise self.failure
        return super().generate_data_key(KeyId, KeySpec, EncryptionContext)

    def decrypt(self, CiphertextBlob, EncryptionContext, KeyId):
        self.decrypt_calls += 1
        if self.decrypt_failure:
            raise self.decrypt_failure
        return super().decrypt(CiphertextBlob, EncryptionContext, KeyId)


class FakeMonotonicClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def kms(monkeypatch) -> CountingKMS:
    fake = CountingKMS()
    monkeypatch.setattr(envelope, "kms_client", lambda: fake)
    monkeypatch.setattr(
        "src.service.webhooks.get_config",
        lambda key, default=None: CODEKB_KEY_ARN if key == "gitcreds.kms_key_arn" else default,
    )
    return fake


@pytest.fixture
def space_id() -> str:
    return f"hook-{uuid4().hex[:12]}"


def seed_space(service, space_id: str, **changes) -> None:
    write_status(
        service,
        space_id,
        {
            "space_id": space_id,
            "status": "READY",
            "git_url": GITHUB_URL,
            "provider": "github",
            "branch": "main",
            "created_by_sub": "creator-sub",
            **changes,
        },
    )


def build_app(*, gates_open: bool) -> FastAPI:
    app = FastAPI()
    app.include_router(webhooks.router, prefix="/api/spaces")
    app.include_router(analysis.router, prefix="/api/spaces")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    if gates_open:
        app.dependency_overrides[gate_write] = lambda: None
        app.dependency_overrides[gate_read] = lambda: None
    return app


@pytest.fixture
def client(service, kms):
    with patch.object(auth_mod, "_REQUIRE_AUTH", False):
        with TestClient(build_app(gates_open=True), raise_server_exceptions=False) as test_client:
            yield test_client


@pytest.fixture
def gated_client(service, kms):
    with (
        patch.object(auth_mod, "_REQUIRE_AUTH", False),
        patch("src.api.gates.require_authorization", return_value=True),
    ):
        with TestClient(build_app(gates_open=False), raise_server_exceptions=False) as test_client:
            yield test_client


def rotate(client, space_id):
    return client.put(f"/api/spaces/{space_id}/webhook", json={})


def stored_envelope(service, space_id) -> dict[str, str]:
    return read_status(service, space_id)["webhook"]["secret_envelope"]


def test_rotate_shows_the_secret_and_stores_only_its_envelope(service, client, space_id, kms):
    seed_space(service, space_id)

    response = rotate(client, space_id)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {"url", "secret", "provider", "created_at"}
    assert body["provider"] == "github"
    assert body["url"].endswith(f"/api/webhooks/github/{space_id}")
    assert len(body["secret"]) == 43
    stored = read_status(service, space_id)["webhook"]
    assert set(stored) == {"provider", "secret_envelope", "created_at", "created_by"}
    assert set(stored["secret_envelope"]) == {"wrapped_key", "nonce", "ciphertext"}
    assert stored["created_at"] == body["created_at"]
    assert body["secret"] not in json.dumps(read_status(service, space_id))
    assert service.space_lock.peek(space_id) is None


def test_the_secret_is_sealed_under_the_space_and_provider(service, client, space_id, kms):
    seed_space(service, space_id)
    secret = rotate(client, space_id).json()["secret"]
    sealed = stored_envelope(service, space_id)
    context = {"space_id": space_id, "provider": "github", "purpose": SECRET_PURPOSE}

    assert envelope.unseal(kms, CODEKB_KEY_ARN, sealed, context) == secret
    for other in (
        {**context, "space_id": "another-space"},
        {**context, "provider": "gitlab"},
        {**context, "purpose": "git-pat"},
    ):
        with pytest.raises(envelope.EnvelopeError):
            envelope.unseal(kms, CODEKB_KEY_ARN, sealed, other)


def test_rotating_again_replaces_the_secret_and_the_envelope(service, client, space_id):
    seed_space(service, space_id)
    first = rotate(client, space_id).json()
    first_envelope = stored_envelope(service, space_id)

    second = rotate(client, space_id).json()

    assert second["secret"] != first["secret"]
    assert stored_envelope(service, space_id) != first_envelope


def test_the_status_response_does_not_show_the_webhook(service, client, space_id):
    seed_space(service, space_id)
    rotate(client, space_id)

    status = client.get(f"/api/spaces/{space_id}/status")

    assert status.status_code == 200
    assert "webhook" not in status.json()
    assert "secret_envelope" not in status.text


def test_rotate_keeps_the_rest_of_the_status(service, client, space_id):
    seed_space(service, space_id, git_commit_hash="abc123")

    rotate(client, space_id)

    status = read_status(service, space_id)
    assert (status["git_commit_hash"], status["created_by_sub"]) == ("abc123", "creator-sub")


def test_a_space_without_a_recorded_provider_is_resolved_from_its_url(service, client, space_id):
    seed_space(service, space_id, provider=None)

    assert rotate(client, space_id).json()["provider"] == "github"


def test_an_upload_space_is_refused_400(service, client, space_id):
    write_status(service, space_id, {"space_id": space_id, "status": "READY"})

    response = rotate(client, space_id)

    assert response.status_code == 400
    assert response.json()["detail"] == (
        "Webhooks need a Git-sourced space on GitHub, GitLab or Bitbucket."
    )
    assert "webhook" not in read_status(service, space_id)


def test_an_unsupported_git_host_is_refused_400(service, client, space_id):
    seed_space(service, space_id, git_url="https://git.example.org/team/repo.git", provider=None)

    assert rotate(client, space_id).status_code == 400


def test_a_space_recorded_on_gitlab_gets_a_gitlab_webhook(service, client, space_id):
    seed_space(service, space_id, git_url="https://gitlab.com/team/repo.git", provider="gitlab")

    assert rotate(client, space_id).json()["provider"] == "gitlab"


def test_a_missing_kms_key_is_refused_400(service, client, space_id, monkeypatch):
    seed_space(service, space_id)
    monkeypatch.setattr("src.service.webhooks.get_config", lambda key, default=None: "")

    response = rotate(client, space_id)

    assert response.status_code == 400
    assert response.json()["detail"] == (
        "Webhooks need CODEKB_GIT_CREDENTIALS_KMS_KEY_ARN to be set."
    )


def test_a_kms_failure_is_503_and_changes_nothing(service, client, space_id, kms):
    seed_space(service, space_id)
    kms.failure = ClientError({"Error": {"Code": "KMSInternalException"}}, "GenerateDataKey")

    response = rotate(client, space_id)

    assert response.status_code == 503
    assert "webhook" not in read_status(service, space_id)
    entries = wait_for_entries(
        service.kb_manager.s3_client, space_id, lambda found: len(found) == 2
    )
    assert [entry["outcome"] for entry in entries] == ["allowed", "failed"]


def test_an_unknown_space_is_404(client, space_id):
    assert rotate(client, space_id).status_code == 404


def test_a_busy_space_is_409_space_busy(service, client, space_id):
    seed_space(service, space_id)
    holder = service.space_lock.acquire(space_id, "analysis")
    try:
        response = rotate(client, space_id)
    finally:
        service.space_lock.release(holder)

    assert response.status_code == 409
    assert response.json()["reason"] == "space_busy"
    assert "webhook" not in read_status(service, space_id)


def test_a_body_with_fields_is_422(service, client, space_id):
    seed_space(service, space_id)

    response = client.put(f"/api/spaces/{space_id}/webhook", json={"provider": "gitlab"})

    assert response.status_code == 422


def test_rotate_works_without_a_body(service, client, space_id):
    seed_space(service, space_id)

    assert client.put(f"/api/spaces/{space_id}/webhook").status_code == 200


def test_rotate_is_audited_without_the_secret(service, client, space_id):
    seed_space(service, space_id)
    secret = rotate(client, space_id).json()["secret"]

    entries = wait_for_entries(
        service.kb_manager.s3_client, space_id, lambda found: len(found) == 2
    )

    assert [(entry["action"], entry["outcome"]) for entry in entries] == [
        ("space.webhook.rotate", "allowed"),
        ("space.webhook.rotate", "succeeded"),
    ]
    assert secret not in json.dumps(entries)


def test_rotate_requires_change_rights_403(service, gated_client, space_id):
    seed_space(service, space_id)
    with (
        patch("src.api.gates.current_auth_context"),
        patch("src.api.gates.repo_access.can_write", side_effect=WriteDenied()),
    ):
        response = rotate(gated_client, space_id)

    assert response.status_code == 403
    assert "webhook" not in read_status(service, space_id)
    entries = wait_for_entries(service.kb_manager.s3_client, space_id, lambda found: bool(found))
    assert [(entry["action"], entry["outcome"]) for entry in entries] == [
        ("space.webhook.rotate", "denied")
    ]


def test_the_secret_is_never_logged(service, client, space_id, caplog):
    seed_space(service, space_id)
    with caplog.at_level(logging.DEBUG):
        secret = rotate(client, space_id).json()["secret"]

    assert secret not in caplog.text


def test_an_opened_secret_is_kept_until_the_cache_period_ends(kms):
    clock = FakeMonotonicClock()
    store = WebhookSecretStore(lambda: kms, lambda: CODEKB_KEY_ARN, cache_seconds=300, clock=clock)
    secret, sealed = store.create("space-a", "github")

    assert store.secret_for("space-a", "github", sealed) == secret
    assert store.secret_for("space-a", "github", sealed) == secret
    assert kms.decrypt_calls == 1
    clock.now += 301
    assert store.secret_for("space-a", "github", sealed) == secret
    assert kms.decrypt_calls == 2


def test_a_rotated_envelope_is_not_served_from_the_old_cache_entry(kms):
    store = WebhookSecretStore(
        lambda: kms, lambda: CODEKB_KEY_ARN, cache_seconds=300, clock=FakeMonotonicClock()
    )
    old_secret, old_sealed = store.create("space-a", "github")
    new_secret, new_sealed = store.create("space-a", "github")
    assert store.secret_for("space-a", "github", old_sealed) == old_secret

    assert store.secret_for("space-a", "github", new_sealed) == new_secret


# ── the receiver ─────────────────────────────────────────────────────────────

REPOSITORY_URLS = {
    "github": "https://github.com/team/repo.git",
    "gitlab": "https://gitlab.com/team/repo.git",
    "bitbucket": "https://bitbucket.org/team/repo.git",
}
PUSH_TO_MAIN = {
    "github": {"ref": "refs/heads/main", "repository": {"default_branch": "main"}},
    "gitlab": {
        "ref": "refs/heads/main",
        "after": "9a3f0c1d",
        "project": {"default_branch": "main"},
    },
    "bitbucket": {
        "push": {"changes": [{"new": {"type": "branch", "name": "main"}}]},
        "repository": {"mainbranch": {"name": "main"}},
    },
}
EVENT_HEADERS = {
    "github": {"x-github-event": "push"},
    "gitlab": {"x-gitlab-event": "Push Hook"},
    "bitbucket": {"x-event-key": "repo:push"},
}


def sign(provider: str, secret: str, body: bytes) -> dict[str, str]:
    digest = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {
        "github": {"x-hub-signature-256": digest},
        "gitlab": {"x-gitlab-token": secret},
        "bitbucket": {"x-hub-signature": digest},
    }[provider]


def delivery(provider: str, secret: str, payload: dict, **header_changes) -> dict:
    """The request keyword arguments of a delivery signed with ``secret``."""
    body = json.dumps(payload).encode()
    headers = {
        **sign(provider, secret, body),
        **EVENT_HEADERS[provider],
        "content-type": "application/json",
        **header_changes,
    }
    return {"content": body, "headers": headers}


def receiver_app() -> FastAPI:
    app = FastAPI()
    app.include_router(webhooks.receiver_router, prefix="/api/webhooks")
    return app


@pytest.fixture
def receiver(service, kms):
    with TestClient(receiver_app(), raise_server_exceptions=False) as test_client:
        yield test_client


def enable_webhook(service, space_id: str, provider: str = "github", **status_changes) -> str:
    """A space with a webhook on ``provider``; returns its secret."""
    seed_space(
        service,
        space_id,
        git_url=REPOSITORY_URLS[provider],
        provider=provider,
        **status_changes,
    )
    return webhooks_of(service).rotate(space_id, "owner@example.com").secret


def push(receiver, provider: str, space_id: str, **request):
    return receiver.post(f"/api/webhooks/{provider}/{space_id}", **request)


class CountingRefresh:
    def __init__(self, *outcomes) -> None:
        self.calls: list[tuple] = []
        self._outcomes = list(outcomes)
        self._guard = threading.Lock()

    def fail_next(self, error: Exception) -> None:
        self._outcomes.append(error)

    def __call__(self, space_id, actor=None, actor_sub=None):
        with self._guard:
            self.calls.append((space_id, actor, actor_sub))
            outcome = self._outcomes.pop(0) if self._outcomes else None
        if outcome is not None:
            raise outcome
        return {"space_id": space_id, "status": "SUBMITTED"}


@pytest.fixture
def refresh(service, monkeypatch) -> CountingRefresh:
    counting = CountingRefresh()
    monkeypatch.setattr(service, "refresh_space", counting)
    return counting


@pytest.mark.parametrize("provider", ["github", "gitlab", "bitbucket"])
def test_a_signed_push_to_the_tracked_branch_starts_a_refresh(
    service, receiver, refresh, space_id, provider
):
    secret = enable_webhook(service, space_id, provider)

    response = push(
        receiver, provider, space_id, **delivery(provider, secret, PUSH_TO_MAIN[provider])
    )

    assert response.status_code == 202
    assert response.json() == {"result": "started"}
    assert refresh.calls == [(space_id, "webhook", "creator-sub")]
    (entry,) = entries_for(service.kb_manager.s3_client, space_id)
    assert entry["actor"] == {"subject": f"webhook:{provider}", "auth_mode": "webhook_signature"}
    assert (entry["action"], entry["outcome"]) == ("space.webhook.refresh", "allowed")
    assert entry["detail"] == {"provider": provider, "branch": "main"}
    assert secret not in json.dumps(entry)


@pytest.mark.parametrize("provider", ["github", "gitlab", "bitbucket"])
def test_a_wrong_signature_is_401_audited_and_starts_nothing(
    service, receiver, refresh, space_id, provider, caplog
):
    secret = enable_webhook(service, space_id, provider)
    request = delivery(provider, "not-the-secret", PUSH_TO_MAIN[provider])

    with caplog.at_level(logging.INFO):
        response = push(receiver, provider, space_id, **request)

    assert response.status_code == 401
    assert response.json() == {"detail": "Signature verification failed."}
    assert refresh.calls == []
    (entry,) = entries_for(service.kb_manager.s3_client, space_id)
    assert entry["actor"] == {"subject": f"webhook:{provider}", "auth_mode": "webhook_signature"}
    assert (entry["action"], entry["outcome"]) == ("space.webhook.refresh", "denied")
    assert entry["detail"] == {"reason": "bad_signature"}
    assert (
        f"webhook.rejected provider={provider} space={space_id} reason=bad_signature" in caplog.text
    )
    presented = {value for value in request["headers"].values() if "not-the-secret" in value}
    assert not any(value in caplog.text for value in presented | {secret})


def test_a_valid_signature_over_another_body_is_refused(service, receiver, refresh, space_id):
    secret = enable_webhook(service, space_id)
    request = delivery("github", secret, PUSH_TO_MAIN["github"])
    request["content"] = request["content"] + b" "

    assert push(receiver, "github", space_id, **request).status_code == 401
    assert refresh.calls == []


def test_a_missing_signature_header_is_refused(service, receiver, refresh, space_id):
    secret = enable_webhook(service, space_id)
    request = delivery("github", secret, PUSH_TO_MAIN["github"])
    del request["headers"]["x-hub-signature-256"]

    assert push(receiver, "github", space_id, **request).status_code == 401
    assert refresh.calls == []


def test_an_unknown_space_answers_401_like_a_bad_signature(service, receiver, refresh, space_id):
    response = push(
        receiver, "github", space_id, **delivery("github", "any", PUSH_TO_MAIN["github"])
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Signature verification failed."}
    assert entries_for(service.kb_manager.s3_client, space_id) == []


def test_a_space_without_a_webhook_answers_401_and_is_not_audited(
    service, receiver, refresh, space_id
):
    seed_space(service, space_id)

    response = push(
        receiver, "github", space_id, **delivery("github", "any", PUSH_TO_MAIN["github"])
    )

    assert response.status_code == 401
    assert refresh.calls == []
    assert entries_for(service.kb_manager.s3_client, space_id) == []


def test_a_delivery_for_another_provider_than_the_space_webhook_is_401(
    service, receiver, refresh, space_id
):
    secret = enable_webhook(service, space_id, "github")

    response = push(
        receiver, "gitlab", space_id, **delivery("gitlab", secret, PUSH_TO_MAIN["gitlab"])
    )

    assert response.status_code == 401
    assert refresh.calls == []


def test_an_unsupported_provider_is_404(receiver, space_id):
    assert push(receiver, "gitea", space_id, content=b"{}").status_code == 404


def test_a_push_to_another_branch_is_acknowledged_and_ignored(service, receiver, refresh, space_id):
    secret = enable_webhook(service, space_id)
    payload = {**PUSH_TO_MAIN["github"], "ref": "refs/heads/feature"}

    response = push(receiver, "github", space_id, **delivery("github", secret, payload))

    assert response.status_code == 202
    assert response.json() == {"result": "ignored", "reason": "branch"}
    assert refresh.calls == []
    assert entries_for(service.kb_manager.s3_client, space_id) == []


def test_a_ping_is_acknowledged_and_ignored(service, receiver, refresh, space_id):
    secret = enable_webhook(service, space_id)

    response = push(
        receiver,
        "github",
        space_id,
        **delivery(
            "github", secret, {"zen": "Keep it logically awesome."}, **{"x-github-event": "ping"}
        ),
    )

    assert response.status_code == 202
    assert response.json() == {"result": "ignored", "reason": "event"}
    assert refresh.calls == []


def test_a_space_without_a_recorded_branch_follows_the_default_branch(
    service, receiver, refresh, space_id
):
    secret = enable_webhook(service, space_id, branch=None)
    on_default = {**PUSH_TO_MAIN["github"], "repository": {"default_branch": "trunk"}}

    ignored = push(
        receiver,
        "github",
        space_id,
        **delivery(
            "github", secret, PUSH_TO_MAIN["github"] | {"repository": {"default_branch": "trunk"}}
        ),
    )
    started = push(
        receiver,
        "github",
        space_id,
        **delivery("github", secret, {**on_default, "ref": "refs/heads/trunk"}),
    )

    assert ignored.json()["result"] == "ignored"
    assert started.json() == {"result": "started"}
    assert len(refresh.calls) == 1


def test_a_deleted_branch_is_ignored(service, receiver, refresh, space_id):
    secret = enable_webhook(service, space_id)

    response = push(
        receiver,
        "github",
        space_id,
        **delivery("github", secret, {**PUSH_TO_MAIN["github"], "deleted": True}),
    )

    assert response.json() == {"result": "ignored", "reason": "branch"}
    assert refresh.calls == []


def test_a_busy_refresh_sets_one_follow_up_however_many_pushes_arrive(service, receiver, space_id):
    secret = enable_webhook(service, space_id)
    holder = service.space_lock.acquire(space_id, "refresh")
    try:
        responses = [
            push(receiver, "github", space_id, **delivery("github", secret, PUSH_TO_MAIN["github"]))
            for _ in range(3)
        ]
        record = service.space_lock.peek(space_id)
    finally:
        service.space_lock.release(holder)

    assert [response.json() for response in responses] == [{"result": "queued"}] * 3
    assert record.follow_up_requested is True
    assert record.operation == "refresh"
    assert read_status(service, space_id)["status"] == "READY"
    entries = entries_for(service.kb_manager.s3_client, space_id)
    assert [e["outcome"] for e in entries].count("succeeded") == 3
    assert all(e["detail"].get("queued") for e in entries if e["outcome"] == "succeeded")


def test_a_push_while_another_operation_runs_is_queued_too(service, receiver, space_id):
    secret = enable_webhook(service, space_id)
    holder = service.space_lock.acquire(space_id, "analysis")
    try:
        response = push(
            receiver, "github", space_id, **delivery("github", secret, PUSH_TO_MAIN["github"])
        )
        record = service.space_lock.peek(space_id)
    finally:
        service.space_lock.release(holder)

    assert response.json() == {"result": "queued"}
    assert record.operation == "analysis" and record.follow_up_requested is True


def test_a_lock_released_between_the_refusal_and_the_flag_is_retried(
    service, receiver, space_id, monkeypatch
):
    secret = enable_webhook(service, space_id)
    counting = CountingRefresh(SpaceBusyError(space_id, operation="refresh"))
    monkeypatch.setattr(service, "refresh_space", counting)

    response = push(
        receiver, "github", space_id, **delivery("github", secret, PUSH_TO_MAIN["github"])
    )

    assert response.json() == {"result": "started"}
    assert len(counting.calls) == 2


def test_a_full_pipeline_pool_is_503_so_the_provider_can_retry(
    service, receiver, space_id, monkeypatch
):
    secret = enable_webhook(service, space_id)
    monkeypatch.setattr(
        service, "refresh_space", CountingRefresh(PipelineCapacityError(limit=1, retry_after=60))
    )

    response = push(
        receiver, "github", space_id, **delivery("github", secret, PUSH_TO_MAIN["github"])
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "Refresh capacity is full; retry later."}
    outcomes = [e["outcome"] for e in entries_for(service.kb_manager.s3_client, space_id)]
    assert outcomes == ["allowed", "failed"]


def test_a_space_that_cannot_be_refreshed_is_acknowledged_not_retried(
    service, receiver, space_id, monkeypatch
):
    secret = enable_webhook(service, space_id)
    monkeypatch.setattr(
        service,
        "refresh_space",
        CountingRefresh(ServiceError("Space is not ready (status: FAILED).", status_code=409)),
    )

    response = push(
        receiver, "github", space_id, **delivery("github", secret, PUSH_TO_MAIN["github"])
    )

    assert response.status_code == 202
    assert response.json() == {"result": "ignored", "reason": "not_ready"}


def test_a_payload_that_is_not_json_is_400_only_after_the_signature_passes(
    service, receiver, refresh, space_id
):
    secret = enable_webhook(service, space_id)
    body = b"not json"
    headers = {**sign("github", secret, body), **EVENT_HEADERS["github"]}

    signed = push(receiver, "github", space_id, content=body, headers=headers)
    unsigned = push(receiver, "github", space_id, content=body, headers=EVENT_HEADERS["github"])

    assert signed.status_code == 400
    assert unsigned.status_code == 401
    assert refresh.calls == []


def test_a_json_array_payload_is_400(service, receiver, refresh, space_id):
    secret = enable_webhook(service, space_id)
    body = b"[1, 2]"

    response = push(
        receiver,
        "github",
        space_id,
        content=body,
        headers={**sign("github", secret, body), **EVENT_HEADERS["github"]},
    )

    assert response.status_code == 400


def test_a_body_over_the_cap_is_413_before_any_space_is_read(
    service, receiver, space_id, monkeypatch
):
    monkeypatch.setattr("src.api.routes.webhooks.get_positive_int", lambda key: 64)
    reads = []
    monkeypatch.setattr(service.status_store, "read_status_strictly", lambda sid: reads.append(sid))

    declared = push(
        receiver, "github", space_id, content=b"x" * 65, headers={"x-hub-signature-256": "bad"}
    )
    streamed = push(receiver, "github", space_id, content=iter([b"x" * 40, b"x" * 40]))

    assert (declared.status_code, streamed.status_code) == (413, 413)
    assert declared.json() == {"detail": "Payload too large."}
    assert reads == []


def test_a_body_exactly_at_the_cap_is_read(service, receiver, space_id, monkeypatch):
    monkeypatch.setattr("src.api.routes.webhooks.get_positive_int", lambda key: 64)

    response = push(receiver, "github", space_id, content=b"x" * 64)

    assert response.status_code == 401


def test_a_kms_failure_while_opening_the_secret_is_503(service, receiver, refresh, space_id, kms):
    secret = enable_webhook(service, space_id)
    kms.decrypt_failure = ClientError({"Error": {"Code": "KMSInternalException"}}, "Decrypt")

    response = push(
        receiver, "github", space_id, **delivery("github", secret, PUSH_TO_MAIN["github"])
    )

    assert response.status_code == 503
    assert refresh.calls == []


def test_a_failed_status_read_is_503_not_401(service, receiver, space_id, monkeypatch):
    def unreadable(requested_space_id):
        raise OSError("bucket unreachable")

    monkeypatch.setattr(service.status_store, "read_status_strictly", unreadable)

    response = push(
        receiver, "github", space_id, **delivery("github", "any", PUSH_TO_MAIN["github"])
    )

    assert response.status_code == 503


def test_a_refresh_is_not_started_when_the_audit_log_is_unavailable(
    service, receiver, refresh, space_id, monkeypatch
):
    from src.persistence.conditional_store import ConditionalStoreError

    secret = enable_webhook(service, space_id)

    def unreachable(*args, **kwargs):
        raise ConditionalStoreError("bucket unreachable")

    monkeypatch.setattr(service.audit._store, "put", unreachable)

    response = push(
        receiver, "github", space_id, **delivery("github", secret, PUSH_TO_MAIN["github"])
    )

    assert response.status_code == 503
    assert refresh.calls == []


def test_the_secret_signature_and_payload_are_never_logged(service, kms, space_id, refresh, caplog):
    from src.api.app import log_requests

    app = receiver_app()
    app.middleware("http")(log_requests)
    secret = enable_webhook(service, space_id, "gitlab")
    request = delivery("gitlab", secret, {**PUSH_TO_MAIN["gitlab"], "marker": "payload-marker-7"})
    wrong = delivery("gitlab", "wrong-token-9", PUSH_TO_MAIN["gitlab"])

    with caplog.at_level(logging.DEBUG), TestClient(app) as client:
        push(client, "gitlab", space_id, **request)
        push(client, "gitlab", space_id, **wrong)
        github_secret = enable_webhook(service, f"{space_id}-gh", "github")
        github = delivery("github", github_secret, PUSH_TO_MAIN["github"])
        push(client, "github", f"{space_id}-gh", **github)

    for hidden in (
        secret,
        "wrong-token-9",
        "payload-marker-7",
        github["headers"]["x-hub-signature-256"],
        github_secret,
    ):
        assert hidden not in caplog.text


# ── follow-up on release ─────────────────────────────────────────────────────


class RefusedWhileLocked(CountingRefresh):
    """A refresh that is refused, like the real one, while any operation holds the space."""

    def __init__(self, lock) -> None:
        super().__init__()
        self._lock = lock

    def __call__(self, space_id, actor=None, actor_sub=None):
        holder = self._lock.peek(space_id)
        if holder is not None:
            raise SpaceBusyError(space_id, operation=holder.operation)
        return super().__call__(space_id, actor, actor_sub)


@pytest.fixture
def follow_ups(service, monkeypatch) -> CountingRefresh:
    """The lock hands a requested follow-up to the webhook service, as the application wires it."""
    counting = RefusedWhileLocked(service.space_lock)
    monkeypatch.setattr(service, "refresh_space", counting)
    service.space_lock.follow_up_starter = webhooks_of(service).start_follow_up
    return counting


def test_releasing_a_lock_with_a_follow_up_request_starts_exactly_one_refresh(
    service, receiver, follow_ups, space_id
):
    secret = enable_webhook(service, space_id)
    holder = service.space_lock.acquire(space_id, "refresh")
    for _ in range(3):
        push(receiver, "github", space_id, **delivery("github", secret, PUSH_TO_MAIN["github"]))
    assert follow_ups.calls == []

    assert service.space_lock.release(holder) is True

    assert follow_ups.calls == [(space_id, "webhook", "creator-sub")]
    assert service.space_lock.peek(space_id) is None


def test_the_follow_up_is_audited_as_the_webhook(service, receiver, follow_ups, space_id):
    secret = enable_webhook(service, space_id)
    holder = service.space_lock.acquire(space_id, "refresh")
    push(receiver, "github", space_id, **delivery("github", secret, PUSH_TO_MAIN["github"]))

    service.space_lock.release(holder)

    entries = entries_for(service.kb_manager.s3_client, space_id)
    follow_up = entries[-1]
    assert follow_up["actor"] == {"subject": "webhook:github", "auth_mode": "webhook_signature"}
    assert (follow_up["action"], follow_up["outcome"]) == ("space.webhook.refresh", "allowed")
    assert follow_up["detail"] == {"provider": "github", "follow_up": True}


def test_releasing_a_lock_nobody_asked_a_follow_up_of_starts_nothing(service, follow_ups, space_id):
    seed_space(service, space_id)
    holder = service.space_lock.acquire(space_id, "refresh")

    service.space_lock.release(holder)

    assert follow_ups.calls == []


def test_a_follow_up_the_pool_cannot_take_is_dropped_and_logged(
    service, receiver, follow_ups, space_id, caplog
):
    secret = enable_webhook(service, space_id)
    holder = service.space_lock.acquire(space_id, "refresh")
    push(receiver, "github", space_id, **delivery("github", secret, PUSH_TO_MAIN["github"]))
    follow_ups.fail_next(PipelineCapacityError(limit=1, retry_after=60))
    with caplog.at_level(logging.WARNING):
        assert service.space_lock.release(holder) is True

    assert f"webhook.follow_up_dropped space={space_id} reason=PipelineCapacityError" in caplog.text
    assert service.space_lock.peek(space_id) is None


def test_a_follow_up_for_a_space_that_is_gone_is_skipped(service, follow_ups, space_id):
    seed_space(service, space_id)
    holder = service.space_lock.acquire(space_id, "delete")
    service.space_lock.request_follow_up(space_id)
    service.kb_manager.s3_client.delete_object(
        Bucket="codekb-knowledgebase", Key=f"spaces/{space_id}/status.json"
    )

    service.space_lock.release(holder)

    assert follow_ups.calls == []


def test_a_surrendered_lock_does_not_start_a_follow_up(service, follow_ups, space_id):
    seed_space(service, space_id)
    holder = service.space_lock.acquire(space_id, "refresh")
    service.space_lock.request_follow_up(space_id)
    service.space_lock.surrender(holder, hand_over=False)

    assert service.space_lock.release(holder) is False
    assert follow_ups.calls == []


@pytest.mark.anyio
async def test_the_application_wires_the_follow_up_starter_at_startup():
    from src.api import lifespan as lifespan_module
    from src.service.codekb_service import CodeKBService

    session_manager = MagicMock()
    session_manager.run = _null_async_context

    with (
        patch.object(lifespan_module, "get_mcp_session_manager", lambda: session_manager),
        patch.object(lifespan_module, "sweep_source_cache_scratch", lambda: 0),
    ):
        async with lifespan_module.lifespan(MagicMock()):
            starter = CodeKBService.instance().space_lock.follow_up_starter

    assert starter == webhooks_of(CodeKBService.instance()).start_follow_up


@asynccontextmanager
async def _null_async_context():
    yield


# ── signatures and events ────────────────────────────────────────────────────

BODY = b'{"ref": "refs/heads/main"}'


@pytest.mark.parametrize(
    ("provider", "headers", "expected"),
    [
        ("github", sign("github", "s3cret", BODY), True),
        ("github", sign("github", "other", BODY), False),
        (
            "github",
            {"x-hub-signature-256": sign("github", "s3cret", BODY)["x-hub-signature-256"][7:]},
            False,
        ),
        ("github", {}, False),
        ("github", sign("bitbucket", "s3cret", BODY), False),
        ("bitbucket", sign("bitbucket", "s3cret", BODY), True),
        ("bitbucket", sign("bitbucket", "other", BODY), False),
        ("bitbucket", sign("github", "s3cret", BODY), False),
        ("gitlab", {"x-gitlab-token": "s3cret"}, True),
        ("gitlab", {"x-gitlab-token": "s3cret "}, False),
        ("gitlab", {"x-gitlab-token": "é"}, False),
        ("gitlab", {}, False),
        ("gitea", sign("github", "s3cret", BODY), False),
    ],
)
def test_signature_verification(provider, headers, expected):
    assert verify_signature(provider, headers, BODY, "s3cret") is expected


def test_signatures_are_compared_in_constant_time():
    with patch("src.service.webhook_events.hmac.compare_digest", return_value=True) as compare:
        assert verify_signature("gitlab", {"x-gitlab-token": "anything"}, BODY, "s3cret")
        assert verify_signature("github", sign("github", "other", BODY), BODY, "s3cret")
    assert compare.call_count == 2


@pytest.mark.parametrize(
    ("provider", "headers", "payload", "expected"),
    [
        (
            "github",
            EVENT_HEADERS["github"],
            PUSH_TO_MAIN["github"],
            PushEvent(True, ("main",), "main"),
        ),
        ("github", {"x-github-event": "ping"}, {"zen": "x"}, PushEvent(False, (), None)),
        ("github", EVENT_HEADERS["github"], {"ref": "refs/tags/v1"}, PushEvent(True, (), None)),
        (
            "github",
            EVENT_HEADERS["github"],
            {"ref": "refs/heads/a/b", "deleted": True},
            PushEvent(True, (), None),
        ),
        (
            "github",
            EVENT_HEADERS["github"],
            {"ref": "refs/heads/release/1.0"},
            PushEvent(True, ("release/1.0",), None),
        ),
        (
            "gitlab",
            EVENT_HEADERS["gitlab"],
            PUSH_TO_MAIN["gitlab"],
            PushEvent(True, ("main",), "main"),
        ),
        (
            "gitlab",
            {"x-gitlab-event": "Tag Push Hook"},
            PUSH_TO_MAIN["gitlab"],
            PushEvent(False, (), "main"),
        ),
        (
            "gitlab",
            EVENT_HEADERS["gitlab"],
            {"ref": "refs/heads/main", "after": "0" * 40},
            PushEvent(True, (), None),
        ),
        (
            "bitbucket",
            EVENT_HEADERS["bitbucket"],
            PUSH_TO_MAIN["bitbucket"],
            PushEvent(True, ("main",), "main"),
        ),
        (
            "bitbucket",
            EVENT_HEADERS["bitbucket"],
            {
                "push": {
                    "changes": [
                        {"new": {"type": "branch", "name": "a"}},
                        {"new": {"type": "tag", "name": "t"}},
                        {"new": None},
                        {"new": {"type": "branch", "name": "b"}},
                    ]
                }
            },
            PushEvent(True, ("a", "b"), None),
        ),
        ("bitbucket", {"x-event-key": "pullrequest:created"}, {}, PushEvent(False, (), None)),
        (
            "bitbucket",
            EVENT_HEADERS["bitbucket"],
            {"push": {"changes": "nope"}, "repository": []},
            PushEvent(True, (), None),
        ),
    ],
)
def test_parse_push(provider, headers, payload, expected):
    assert parse_push(provider, headers, payload) == expected


# ── the public route list ────────────────────────────────────────────────────

_PUBLIC_ROUTE_PROBE = """
import json
from starlette.testclient import TestClient
from src.api import auth
from src.api.app import app

assert auth.is_auth_enforced()
with TestClient(app) as client:
    results = {
        "POST webhook, unsupported provider": client.post("/api/webhooks/gitea/x").status_code,
        "POST webhook, oversized body": client.post(
            "/api/webhooks/github/x", content=b"x" * (1024 * 1024 + 1)
        ).status_code,
        "GET /api/spaces": client.get("/api/spaces").status_code,
        "PUT webhook secret": client.put("/api/spaces/x/webhook", json={}).status_code,
        "POST beside the webhook path": client.post("/api/webhookz/github/x").status_code,
    }
print("RESULTS=" + json.dumps(results))
"""


def test_the_receiver_is_public_but_other_api_routes_still_need_a_token():
    pytest.importorskip("jwt")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("CODEKB_COGNITO_") and key != "CODEKB_REQUIRE_AUTH"
    }
    env.update(
        CODEKB_REQUIRE_AUTHENTICATION="true",
        CODEKB_COGNITO_USER_POOL_ID="us-east-1_WebhookProbe",
        CODEKB_COGNITO_APP_CLIENT_IDS="webhook-probe-client",
        PYTHONPATH=str(BACKEND_DIR),
        OTEL_LOGS_EXPORTER=env.get("OTEL_LOGS_EXPORTER", "none"),
        CODEKB_BEDROCK_GUARDRAIL_ENABLED=env.get("CODEKB_BEDROCK_GUARDRAIL_ENABLED", "false"),
        CODEKB_LLM_STARTUP_CHECK=env.get("CODEKB_LLM_STARTUP_CHECK", "false"),
    )
    proc = subprocess.run(
        [sys.executable, "-c", _PUBLIC_ROUTE_PROBE],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULTS=")), None)
    assert line, f"probe failed (rc={proc.returncode}):\n{proc.stderr[-3000:]}"
    assert json.loads(line[len("RESULTS=") :]) == {
        "POST webhook, unsupported provider": 404,
        "POST webhook, oversized body": 413,
        "GET /api/spaces": 401,
        "PUT webhook secret": 401,
        "POST beside the webhook path": 401,
    }
