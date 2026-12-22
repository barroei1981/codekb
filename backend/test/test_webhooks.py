"""Push webhooks: the per-space secret, its rotation, and what the routes and the log reveal."""

import json
import logging
from unittest.mock import patch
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
from src.service.webhooks import SECRET_PURPOSE, WebhookSecretStore
from test import refresh_characterization_support as support
from test.audit_support import wait_for_entries
from test.refresh_characterization_support import read_status, write_status
from test.test_git_credentials import FakeKMS

service = pytest.fixture(support.get_service)

CODEKB_KEY_ARN = FakeKMS().key_arn
GITHUB_URL = "https://github.com/team/repo.git"


class CountingKMS(FakeKMS):
    def __init__(self) -> None:
        super().__init__()
        self.decrypt_calls = 0
        self.failure: ClientError | None = None

    def generate_data_key(self, KeyId, KeySpec, EncryptionContext):
        if self.failure:
            raise self.failure
        return super().generate_data_key(KeyId, KeySpec, EncryptionContext)

    def decrypt(self, CiphertextBlob, EncryptionContext, KeyId):
        self.decrypt_calls += 1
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
