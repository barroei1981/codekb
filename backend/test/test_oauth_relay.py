"""The MCP OAuth relay endpoints, with the pending sign-ins kept in the KB bucket."""

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from src.api.oauth_relay import register_oauth_relay
from src.core.config import ConfigurationManager
from src.persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError
from src.persistence.oauth_relay_store import (
    RELAY_PREFIX,
    OAuthRelayCleanup,
    OAuthRelayStore,
    relay_ref,
)

BUCKET = "codekb-knowledgebase"
PUBLIC_BASE = "https://codekb.example.com"
CLIENT_REDIRECT = "http://localhost:3000/callback"
TTL_SECONDS = 600
COGNITO_CONFIG = {
    "domain_url": "https://auth.example.com",
    "mcp_client_id": "mcp-client-id",
    "region": "eu-west-1",
    "user_pool_id": "eu-west-1_pool",
    "public_base_url": PUBLIC_BASE,
    "idp_name": None,
}


class FakeClock:
    def __init__(self, now: datetime | None = None) -> None:
        self.now = now or datetime.now(timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def conditional_store(mock_s3) -> ConditionalObjectStore:
    return ConditionalObjectStore(mock_s3, BUCKET)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def relay_store(conditional_store, clock) -> OAuthRelayStore:
    return OAuthRelayStore(conditional_store, ttl_seconds=TTL_SECONDS, clock=clock)


@pytest.fixture
def state() -> str:
    return f"state-{uuid4().hex}"


def _replica(relay_store: OAuthRelayStore) -> TestClient:
    app = FastAPI()
    with patch("src.api.oauth_relay.get_cognito_config", return_value=COGNITO_CONFIG):
        register_oauth_relay(app, relay_store)
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def client(relay_store) -> TestClient:
    return _replica(relay_store)


def _authorize(client: TestClient, state: str, redirect_uri: str = CLIENT_REDIRECT, **extra: str):
    return client.get(
        "/oauth2/authorize",
        params={"state": state, "redirect_uri": redirect_uri, "response_type": "code", **extra},
    )


def _callback(client: TestClient, state: str, code: str = "the-code"):
    return client.get("/oauth2/callback", params={"state": state, "code": code})


def _without_query(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def test_registers_the_six_relay_endpoints(client):
    paths = {route.path for route in client.app.routes}

    assert {
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-authorization-server",
        "/oauth2/register",
        "/oauth2/authorize",
        "/oauth2/callback",
        "/oauth2/token",
    } <= paths


def test_authorize_sends_the_client_to_cognito_with_the_relay_callback(client, state):
    response = _authorize(client, state)

    sent = parse_qs(urlparse(response.headers["location"]).query)
    assert response.status_code == 302
    assert (
        _without_query(response.headers["location"]) == "https://auth.example.com/oauth2/authorize"
    )
    assert sent["redirect_uri"] == [f"{PUBLIC_BASE}/oauth2/callback"]
    assert sent["client_id"] == ["mcp-client-id"]
    assert sent["state"] == [state]


def test_callback_relays_the_code_to_the_client_redirect(client, state):
    _authorize(client, state)

    response = _callback(client, state)

    relayed = urlparse(response.headers["location"])
    assert response.status_code == 302
    assert _without_query(response.headers["location"]) == CLIENT_REDIRECT
    assert parse_qs(relayed.query) == {"state": [state], "code": ["the-code"]}


def test_authorize_on_replica_a_callback_on_replica_b(conditional_store, clock, state):
    replica_a = _replica(OAuthRelayStore(conditional_store, ttl_seconds=TTL_SECONDS, clock=clock))
    replica_b = _replica(OAuthRelayStore(conditional_store, ttl_seconds=TTL_SECONDS, clock=clock))

    authorized = _authorize(replica_a, state, client_id="the-client")
    relayed = _callback(replica_b, state, code="from-cognito")

    assert authorized.status_code == 302
    assert relayed.status_code == 302
    assert _without_query(relayed.headers["location"]) == CLIENT_REDIRECT
    assert parse_qs(urlparse(relayed.headers["location"]).query)["code"] == ["from-cognito"]


def test_the_record_holds_the_client_and_redirect_and_an_expiry(
    client, conditional_store, clock, state
):
    _authorize(client, state, client_id="the-client")

    body, _ = conditional_store.read_json(OAuthRelayStore.key_for(state))

    assert body == {
        "schema_version": 1,
        "redirect_uri": CLIENT_REDIRECT,
        "client_id": "the-client",
        "created_at": clock.now.isoformat(),
        "expires_at": (clock.now + timedelta(seconds=TTL_SECONDS)).isoformat(),
    }


def test_state_used_once(client, state):
    _authorize(client, state)

    first = _callback(client, state)
    second = _callback(client, state)

    assert first.status_code == 302
    assert second.status_code == 400
    assert second.json() == {
        "error": "invalid_state",
        "message": "No pending authorization for this state",
    }


def test_two_callbacks_racing_for_one_state_relay_it_at_most_once(
    relay_store, conditional_store, state
):
    relay_store.create(state, CLIENT_REDIRECT, "client")

    with patch.object(conditional_store, "delete_if_match", return_value=False):
        loser = relay_store.take(state)

    assert loser is None
    assert relay_store.take(state) is not None


def test_expired_record_refused(client, clock, state):
    _authorize(client, state)
    clock.advance(TTL_SECONDS)

    response = _callback(client, state)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_state"


def test_a_record_just_inside_its_lifetime_is_relayed(client, clock, state):
    _authorize(client, state)
    clock.advance(TTL_SECONDS - 1)

    assert _callback(client, state).status_code == 302


def test_callback_with_an_unknown_or_empty_state_is_refused(client):
    unknown = _callback(client, f"never-seen-{uuid4().hex}")
    empty = client.get("/oauth2/callback", params={"code": "c"})

    assert unknown.status_code == 400
    assert empty.status_code == 400
    assert empty.json()["error"] == "invalid_state"


def test_authorize_without_state_creates_no_record(client, conditional_store):
    before = conditional_store.list_keys(RELAY_PREFIX)

    response = client.get(
        "/oauth2/authorize", params={"redirect_uri": CLIENT_REDIRECT, "response_type": "code"}
    )

    assert response.status_code == 302
    assert conditional_store.list_keys(RELAY_PREFIX) == before


def test_authorize_refuses_a_redirect_that_is_not_loopback(client, conditional_store, state):
    response = _authorize(client, state, redirect_uri="https://evil.example.com/cb")

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"
    assert conditional_store.read_json(OAuthRelayStore.key_for(state)) is None


def test_state_reuse_refused_400(client, conditional_store, state):
    _authorize(client, state, client_id="first")

    response = _authorize(client, state, redirect_uri="http://localhost:9999/other")

    assert response.status_code == 400
    assert response.json() == {
        "error": "invalid_request",
        "error_description": "state is already in use",
    }
    body, _ = conditional_store.read_json(OAuthRelayStore.key_for(state))
    assert body["redirect_uri"] == CLIENT_REDIRECT


def test_store_error_503(client, relay_store, state):
    with patch.object(relay_store, "create", side_effect=ConditionalStoreError("s3 down")):
        authorize = _authorize(client, state)
    with patch.object(relay_store, "take", side_effect=ConditionalStoreError("s3 down")):
        callback = _callback(client, state)

    assert authorize.status_code == 503
    assert authorize.json() == {"error": "temporarily_unavailable"}
    assert callback.status_code == 503
    assert callback.json() == {"error": "temporarily_unavailable"}


def test_state_not_in_key(client, conditional_store, state):
    _authorize(client, state)

    keys = conditional_store.list_keys(RELAY_PREFIX)

    assert OAuthRelayStore.key_for(state) in keys
    assert all(state not in key for key in keys)


def _relay_log_text(caplog) -> str:
    """What the relay's own loggers wrote; the test client's HTTP logger prints request URLs."""
    return "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name in ("codekb.api", "src.persistence.oauth_relay_store")
    )


def test_logs_never_contain_state(client, state, caplog):
    with caplog.at_level(logging.DEBUG):
        _authorize(client, state)
        _callback(client, state)
        _callback(client, state)

    relay_log = _relay_log_text(caplog)
    assert state[:16] not in relay_log
    assert f"relay_ref={relay_ref(state)}" in relay_log
    assert "oauth_relay.record_created" in relay_log


def test_state_reuse_is_logged_by_reference(client, state, caplog):
    _authorize(client, state)

    with caplog.at_level(logging.WARNING):
        _authorize(client, state)

    assert f"oauth_relay.state_reused relay_ref={relay_ref(state)}" in _relay_log_text(caplog)


def test_token_proxy_gives_cognito_an_explicit_timeout(client):
    seen: dict[str, object] = {}

    class RecordingClient:
        def __init__(self, **kwargs: object) -> None:
            seen.update(kwargs)

        async def __aenter__(self) -> "RecordingClient":
            return self

        async def __aexit__(self, *exc_info: object) -> None:
            return None

        async def post(self, *args: object, **kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(
                status_code=200,
                content=b"{}",
                headers={"content-type": "application/json"},
            )

    with patch("src.api.oauth_relay.httpx.AsyncClient", RecordingClient):
        response = client.post("/oauth2/token", content="grant_type=authorization_code&code=c")

    assert response.status_code == 200
    assert seen == {"timeout": 10.0}


def test_register_returns_the_preregistered_client(client):
    response = client.post("/oauth2/register", json={"client_name": "Cursor"})

    assert response.json()["client_id"] == "mcp-client-id"
    assert response.json()["client_name"] == "Cursor"


def test_metadata_points_the_client_at_the_relay(client):
    document = client.get("/.well-known/oauth-authorization-server").json()

    assert document["issuer"] == PUBLIC_BASE
    assert document["authorization_endpoint"] == f"{PUBLIC_BASE}/oauth2/authorize"


def test_tool_call_after_restart_without_new_login(conditional_store, clock):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issued_at = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "iss": "https://issuer.example.com/pool",
            "sub": "user-sub",
            "email": "user@example.com",
            "email_verified": True,
            "token_use": "id",
            "aud": "app-client",
            "iat": issued_at - timedelta(minutes=5),
            "exp": issued_at + timedelta(hours=1),
        },
        private_key,
        algorithm="RS256",
    )
    jwks_client = SimpleNamespace(
        get_signing_key_from_jwt=lambda _token: SimpleNamespace(key=private_key.public_key())
    )

    def restarted_replica() -> TestClient:
        restarted = FastAPI()
        fresh_relay_store = OAuthRelayStore(conditional_store, ttl_seconds=TTL_SECONDS, clock=clock)
        with patch("src.api.oauth_relay.get_cognito_config", return_value=COGNITO_CONFIG):
            register_oauth_relay(restarted, fresh_relay_store)

        @restarted.get("/whoami")
        def whoami(request: Request) -> dict[str, str | None]:
            from src.api.auth import get_current_user

            user = get_current_user(request)
            return {"email": user.email if user else None}

        return TestClient(restarted)

    with (
        patch("src.api.auth._jwks_client", jwks_client),
        patch("src.api.auth._COGNITO_ISSUER", "https://issuer.example.com/pool"),
        patch("src.api.auth._COGNITO_APP_CLIENT_IDS", ["app-client"]),
    ):
        answer = restarted_replica().get("/whoami", headers={"Authorization": f"Bearer {token}"})

    assert answer.json() == {"email": "user@example.com"}


def test_cleanup_deletes_only_expired(conditional_store, clock):
    live_store = OAuthRelayStore(conditional_store, ttl_seconds=TTL_SECONDS, clock=clock)
    live_store.delete_expired()
    expired_state, live_state = f"expired-{uuid4().hex}", f"live-{uuid4().hex}"
    clock.advance(-2 * TTL_SECONDS)
    live_store.create(expired_state, CLIENT_REDIRECT, "client")
    clock.advance(2 * TTL_SECONDS)
    live_store.create(live_state, CLIENT_REDIRECT, "client")

    deleted = live_store.delete_expired()

    assert deleted == 1
    assert conditional_store.read_json(OAuthRelayStore.key_for(expired_state)) is None
    assert conditional_store.read_json(OAuthRelayStore.key_for(live_state)) is not None
    assert live_store.delete_expired() == 0


def test_the_cleanup_job_deletes_expired_records_and_logs_the_count(
    relay_store, conditional_store, clock, caplog
):
    relay_store.delete_expired()
    earlier = FakeClock(clock.now - timedelta(seconds=2 * TTL_SECONDS))
    OAuthRelayStore(conditional_store, ttl_seconds=TTL_SECONDS, clock=earlier).create(
        f"old-{uuid4().hex}", CLIENT_REDIRECT, "client"
    )
    job = OAuthRelayCleanup(relay_store)

    with caplog.at_level(logging.INFO):
        job.run_once()

    assert (job.name, job.interval_seconds) == ("oauth_relay_cleanup", 3600)
    assert "oauth_relay.cleanup deleted=1" in caplog.text


def test_the_relay_lifetime_has_a_default_and_an_environment_override(monkeypatch):
    default_manager = ConfigurationManager()
    default_manager.load_configuration()
    monkeypatch.setenv("CODEKB_OAUTH_RELAY_TTL_SECONDS", "90")
    overridden_manager = ConfigurationManager()
    overridden_manager.load_configuration()

    assert default_manager.get_config_value("oauth.relay_ttl_seconds") == 600
    assert int(overridden_manager.get_config_value("oauth.relay_ttl_seconds")) == 90
