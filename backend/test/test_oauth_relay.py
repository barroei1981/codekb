"""The MCP OAuth relay endpoints: authorize, callback, token and the metadata documents."""

from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.oauth_relay import register_oauth_relay

PUBLIC_BASE = "https://codekb.example.com"
CLIENT_REDIRECT = "http://localhost:3000/callback"
COGNITO_CONFIG = {
    "domain_url": "https://auth.example.com",
    "mcp_client_id": "mcp-client-id",
    "region": "eu-west-1",
    "user_pool_id": "eu-west-1_pool",
    "public_base_url": PUBLIC_BASE,
    "idp_name": None,
}


def _relay_client() -> TestClient:
    app = FastAPI()
    with patch("src.api.oauth_relay.get_cognito_config", return_value=COGNITO_CONFIG):
        register_oauth_relay(app)
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def client() -> TestClient:
    return _relay_client()


def _authorize(client: TestClient, state: str, redirect_uri: str = CLIENT_REDIRECT):
    return client.get(
        "/oauth2/authorize",
        params={"state": state, "redirect_uri": redirect_uri, "response_type": "code"},
    )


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


def test_authorize_sends_the_client_to_cognito_with_the_relay_callback(client):
    response = _authorize(client, "state-one")

    location = urlparse(response.headers["location"])
    sent = parse_qs(location.query)
    assert response.status_code == 302
    assert f"{location.scheme}://{location.netloc}{location.path}" == (
        "https://auth.example.com/oauth2/authorize"
    )
    assert sent["redirect_uri"] == [f"{PUBLIC_BASE}/oauth2/callback"]
    assert sent["client_id"] == ["mcp-client-id"]
    assert sent["state"] == ["state-one"]


def test_callback_relays_the_code_to_the_client_redirect(client):
    _authorize(client, "state-two")

    response = client.get("/oauth2/callback", params={"state": "state-two", "code": "the-code"})

    relayed = urlparse(response.headers["location"])
    assert response.status_code == 302
    assert f"{relayed.scheme}://{relayed.netloc}{relayed.path}" == CLIENT_REDIRECT
    assert parse_qs(relayed.query) == {"state": ["state-two"], "code": ["the-code"]}


def test_callback_with_an_unknown_state_is_refused(client):
    response = client.get("/oauth2/callback", params={"state": "never-seen", "code": "c"})

    assert response.status_code == 400
    assert response.json() == {
        "error": "invalid_state",
        "message": "No pending authorization for this state",
    }


def test_authorize_refuses_a_redirect_that_is_not_loopback(client):
    response = _authorize(client, "state-three", redirect_uri="https://evil.example.com/cb")

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"


def test_register_returns_the_preregistered_client(client):
    response = client.post("/oauth2/register", json={"client_name": "Cursor"})

    assert response.json()["client_id"] == "mcp-client-id"
    assert response.json()["client_name"] == "Cursor"


def test_metadata_points_the_client_at_the_relay(client):
    document = client.get("/.well-known/oauth-authorization-server").json()

    assert document["issuer"] == PUBLIC_BASE
    assert document["authorization_endpoint"] == f"{PUBLIC_BASE}/oauth2/authorize"
