"""Client ID Metadata Documents: an https client_id is fetched safely and validated before sign-in."""

import asyncio
import datetime
import ipaddress
import json
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test.config_reload_support import set_env_and_reload_config
from src.api import client_metadata
from src.api.client_metadata import (
    ClientMetadata,
    ClientMetadataCache,
    ClientMetadataError,
    fetch_client_metadata,
    validate_client_metadata,
)
from src.api.oauth_relay import register_oauth_relay
from src.core.config import ConfigurationManager, get_config
from src.persistence.conditional_store import ConditionalObjectStore
from src.persistence.oauth_relay_store import OAuthRelayStore
from src.service.errors import ServiceError

BUCKET = "codekb-knowledgebase"
CLIENT_ID_URL = "https://client.example.com/metadata.json"
CLIENT_REDIRECT = "http://localhost:3000/callback"
PUBLIC_ADDRESS = ipaddress.ip_address("93.184.216.34")
MAX_BYTES = 65536
COGNITO_CONFIG = {
    "domain_url": "https://auth.example.com",
    "mcp_client_id": "mcp-client-id",
    "region": "eu-west-1",
    "user_pool_id": "eu-west-1_pool",
    "public_base_url": "https://codekb.example.com",
    "idp_name": None,
}


def _document(**overrides) -> dict:
    document = {
        "client_id": CLIENT_ID_URL,
        "client_name": "Example client",
        "redirect_uris": [CLIENT_REDIRECT],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
    }
    return {**document, **overrides}


def _json_response(document, status_code=200, content_type="application/json") -> httpx.Response:
    return httpx.Response(
        status_code, content=json.dumps(document).encode(), headers={"Content-Type": content_type}
    )


class Origin:
    """The remote host: records every request that reaches the transport."""

    def __init__(self, respond=None) -> None:
        self.requests: list[httpx.Request] = []
        self.client_arguments: list[dict] = []
        self._respond = respond or (lambda request: _json_response(_document()))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._respond(request)


@pytest.fixture(autouse=True)
def _host_resolves_to_a_public_address(monkeypatch):
    monkeypatch.setattr(
        "src.service.outbound_address_policy._resolve_host_addresses",
        lambda hostname: [PUBLIC_ADDRESS],
    )


@pytest.fixture
def origin(monkeypatch) -> Origin:
    served = Origin()
    real_client = httpx.AsyncClient

    def client_on_the_mock_transport(**client_arguments):
        served.client_arguments.append(client_arguments)
        return real_client(transport=httpx.MockTransport(served.handle), **client_arguments)

    monkeypatch.setattr(client_metadata.httpx, "AsyncClient", client_on_the_mock_transport)
    return served


def _fetch(url: str = CLIENT_ID_URL, **overrides):
    arguments = {"timeout_seconds": 5.0, "max_bytes": MAX_BYTES, **overrides}
    return asyncio.run(fetch_client_metadata(url, **arguments))


def _refusal(url: str = CLIENT_ID_URL, **overrides) -> str:
    with pytest.raises(ClientMetadataError) as refused:
        _fetch(url, **overrides)
    return refused.value.reason


def test_a_valid_document_is_fetched_by_the_checked_address_with_the_host_name(origin):
    metadata = _fetch()

    assert metadata == ClientMetadata(
        client_id=CLIENT_ID_URL, redirect_uris=(CLIENT_REDIRECT,), client_name="Example client"
    )
    (request,) = origin.requests
    assert request.url.host == str(PUBLIC_ADDRESS)
    assert request.url.path == "/metadata.json"
    assert request.headers["host"] == "client.example.com"
    assert request.extensions["sni_hostname"] == "client.example.com"
    assert origin.client_arguments[0]["follow_redirects"] is False
    assert origin.client_arguments[0]["verify"] is True


def test_the_query_of_the_client_id_is_kept_in_the_request(origin):
    url = "https://client.example.com/metadata.json?v=2"
    origin._respond = lambda request: _json_response(_document(client_id=url))

    _fetch(url)

    assert origin.requests[0].url.query == b"v=2"


@pytest.mark.parametrize(
    "url",
    [
        "http://client.example.com/metadata.json",
        "ftp://client.example.com/metadata.json",
        "https:///metadata.json",
        "https://user:secret@client.example.com/metadata.json",
        "https://client.example.com/metadata.json#fragment",
    ],
)
def test_a_url_that_is_not_a_plain_https_address_is_refused_without_a_request(origin, url):
    with pytest.raises(ClientMetadataError):
        _fetch(url)

    assert origin.requests == []


@pytest.mark.parametrize("port", ["8443", "80", "444", "99999"])
def test_port_other_than_443_refused(origin, port):
    assert _refusal(f"https://client.example.com:{port}/metadata.json") == (
        "client metadata host is not allowed"
    )
    assert origin.requests == []


def test_port_443_is_accepted(origin):
    url = "https://client.example.com:443/metadata.json"
    origin._respond = lambda request: _json_response(_document(client_id=url))

    assert _fetch(url).client_id == url


@pytest.mark.parametrize(
    "address",
    ["10.0.0.5", "127.0.0.1", "169.254.169.254", "::1", "192.168.0.10", "fd00::1"],
)
def test_private_address_refused_without_fetch(monkeypatch, origin, address):
    monkeypatch.setattr(
        "src.service.outbound_address_policy._resolve_host_addresses",
        lambda hostname: [ipaddress.ip_address(address)],
    )

    assert _refusal() == "client metadata host is not allowed"
    assert origin.requests == []


def test_a_host_with_one_private_address_among_public_ones_is_refused(monkeypatch, origin):
    monkeypatch.setattr(
        "src.service.outbound_address_policy._resolve_host_addresses",
        lambda hostname: [PUBLIC_ADDRESS, ipaddress.ip_address("10.0.0.5")],
    )

    assert _refusal() == "client metadata host is not allowed"
    assert origin.requests == []


def test_private_addresses_stay_refused_when_the_git_opt_in_is_set(monkeypatch, origin):
    monkeypatch.setenv("CODEKB_ALLOW_PRIVATE_GIT_ADDRESSES", "true")
    set_env_and_reload_config(monkeypatch, "CODEKB_ALLOWED_GIT_HOSTS", "10.0.0.5 client.example.com")
    monkeypatch.setattr(
        "src.service.outbound_address_policy._resolve_host_addresses",
        lambda hostname: [ipaddress.ip_address("10.0.0.5")],
    )

    assert _refusal() == "client metadata host is not allowed"
    assert _refusal("https://10.0.0.5/metadata.json") == "client metadata host is not allowed"
    assert origin.requests == []


def test_an_ip_literal_host_is_classified_without_resolving(monkeypatch, origin):
    def fail_if_resolved(hostname):
        raise AssertionError("an IP literal must not be resolved")

    monkeypatch.setattr(
        "src.service.outbound_address_policy._resolve_host_addresses", fail_if_resolved
    )

    assert _refusal("https://127.0.0.1/metadata.json") == "client metadata host is not allowed"
    assert _refusal("https://[::1]/metadata.json") == "client metadata host is not allowed"
    assert origin.requests == []


def test_a_host_that_does_not_resolve_is_refused_as_not_fetched(monkeypatch, origin):
    def unresolvable(hostname):
        raise ServiceError("could not be resolved")

    monkeypatch.setattr("src.service.outbound_address_policy._resolve_host_addresses", unresolvable)

    assert _refusal() == "client metadata could not be fetched"
    assert origin.requests == []


def test_redirect_response_refused(origin):
    origin._respond = lambda request: httpx.Response(
        302, headers={"Location": "https://169.254.169.254/latest/meta-data"}
    )

    assert _refusal() == "client metadata could not be fetched"
    assert len(origin.requests) == 1


@pytest.mark.parametrize("status_code", [204, 301, 404, 500])
def test_a_status_other_than_200_is_refused(origin, status_code):
    origin._respond = lambda request: _json_response(_document(), status_code=status_code)

    assert _refusal() == "client metadata could not be fetched"


def test_oversized_document_refused(origin):
    origin._respond = lambda request: _json_response(_document(client_name="x" * 5000))

    assert _refusal(max_bytes=1024) == "client metadata could not be fetched"


def test_a_document_of_exactly_the_cap_is_accepted(origin):
    body = json.dumps(_document()).encode()
    origin._respond = lambda request: httpx.Response(
        200, content=body, headers={"Content-Type": "application/json"}
    )

    assert _fetch(max_bytes=len(body)).client_id == CLIENT_ID_URL
    assert _refusal(max_bytes=len(body) - 1) == "client metadata could not be fetched"


def test_a_chunked_body_is_cut_off_at_the_cap(origin):
    chunks_sent = []

    async def endless_body():
        while len(chunks_sent) < 1000:
            chunks_sent.append(1)
            yield b"x" * 100

    origin._respond = lambda request: httpx.Response(
        200, content=endless_body(), headers={"Content-Type": "application/json"}
    )

    assert _refusal(max_bytes=1024) == "client metadata could not be fetched"
    assert len(chunks_sent) < 100


def test_timeout_refused(origin):
    def time_out(request):
        raise httpx.ReadTimeout("slow", request=request)

    origin._respond = time_out

    assert _refusal() == "client metadata could not be fetched"


def test_a_server_that_answers_too_slowly_is_cut_off_at_the_deadline(monkeypatch):
    async def slow_handler(request):
        await asyncio.sleep(30)
        return _json_response(_document())

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        client_metadata.httpx,
        "AsyncClient",
        lambda **client_arguments: real_client(
            transport=httpx.MockTransport(slow_handler), **client_arguments
        ),
    )

    assert _refusal(timeout_seconds=0.05) == "client metadata could not be fetched"


def test_a_connection_failure_is_refused(origin):
    def refuse_connection(request):
        raise httpx.ConnectError("refused", request=request)

    origin._respond = refuse_connection

    assert _refusal() == "client metadata could not be fetched"


@pytest.mark.parametrize(
    "body",
    [b"not json", b"[]", b'"text"', b"\xff\xfe", b""],
)
def test_a_body_that_is_not_a_json_object_is_refused(origin, body):
    origin._respond = lambda request: httpx.Response(
        200, content=body, headers={"Content-Type": "application/json"}
    )

    assert _refusal() == "client metadata is not valid JSON"


@pytest.mark.parametrize("content_type", ["text/html", "text/plain", ""])
def test_a_content_type_that_is_not_json_is_refused(origin, content_type):
    origin._respond = lambda request: _json_response(_document(), content_type=content_type)

    assert _refusal() == "client metadata is not valid JSON"


@pytest.mark.parametrize(
    "content_type",
    [
        "application/json",
        "application/json; charset=utf-8",
        "application/ld+json",
        "Application/JSON",
    ],
)
def test_json_content_types_are_accepted(origin, content_type):
    origin._respond = lambda request: _json_response(_document(), content_type=content_type)

    assert _fetch().client_id == CLIENT_ID_URL


def test_client_id_mismatch_refused(origin):
    origin._respond = lambda request: _json_response(
        _document(client_id="https://client.example.com/other.json")
    )

    assert _refusal() == "client metadata client_id does not match"


def test_client_id_must_match_byte_for_byte():
    document = _document(client_id=CLIENT_ID_URL + "/")

    with pytest.raises(ClientMetadataError) as refused:
        validate_client_metadata(document, CLIENT_ID_URL)

    assert refused.value.reason == "client metadata client_id does not match"


def test_confidential_client_refused(origin):
    origin._respond = lambda request: _json_response(
        _document(token_endpoint_auth_method="client_secret_basic")
    )

    assert _refusal() == "client metadata requires an unsupported authentication method"


def test_a_client_without_the_authorization_code_grant_is_refused(origin):
    origin._respond = lambda request: _json_response(_document(grant_types=["implicit"]))

    assert _refusal() == "client metadata requires an unsupported authentication method"


def test_optional_fields_may_be_absent_and_unknown_fields_are_ignored():
    document = {"client_id": CLIENT_ID_URL, "redirect_uris": [CLIENT_REDIRECT], "logo_uri": "x"}

    assert validate_client_metadata(document, CLIENT_ID_URL) == ClientMetadata(
        client_id=CLIENT_ID_URL, redirect_uris=(CLIENT_REDIRECT,), client_name=None
    )


@pytest.mark.parametrize("redirect_uris", [None, "http://localhost/", [], [1], {"a": "b"}])
def test_redirect_uris_must_be_a_non_empty_list_of_strings(redirect_uris):
    document = _document(redirect_uris=redirect_uris)

    with pytest.raises(ClientMetadataError) as refused:
        validate_client_metadata(document, CLIENT_ID_URL)

    assert refused.value.reason == "client metadata is not valid JSON"


def test_cache_hit_skips_fetch(origin):
    cache = ClientMetadataCache(ttl_seconds=300)
    settings = client_metadata.CimdSettings(
        enabled=True, timeout_seconds=5, max_bytes=MAX_BYTES, cache_seconds=300
    )

    first = asyncio.run(
        client_metadata.load_client_metadata(CLIENT_ID_URL, CLIENT_REDIRECT, cache, settings)
    )
    second = asyncio.run(
        client_metadata.load_client_metadata(CLIENT_ID_URL, CLIENT_REDIRECT, cache, settings)
    )

    assert first == second
    assert len(origin.requests) == 1


def test_a_cached_document_still_has_to_list_the_redirect_uri(origin):
    cache = ClientMetadataCache(ttl_seconds=300)
    settings = client_metadata.CimdSettings(
        enabled=True, timeout_seconds=5, max_bytes=MAX_BYTES, cache_seconds=300
    )
    asyncio.run(
        client_metadata.load_client_metadata(CLIENT_ID_URL, CLIENT_REDIRECT, cache, settings)
    )

    with pytest.raises(ClientMetadataError) as refused:
        asyncio.run(
            client_metadata.load_client_metadata(
                CLIENT_ID_URL, "http://localhost:9999/callback", cache, settings
            )
        )

    assert refused.value.reason == "redirect_uri is not registered in client metadata"
    assert len(origin.requests) == 1


def test_a_refused_document_is_not_cached(origin):
    cache = ClientMetadataCache(ttl_seconds=300)
    settings = client_metadata.CimdSettings(
        enabled=True, timeout_seconds=5, max_bytes=MAX_BYTES, cache_seconds=300
    )
    origin._respond = lambda request: _json_response(_document(client_id="https://other/"))

    for _ in range(2):
        with pytest.raises(ClientMetadataError):
            asyncio.run(
                client_metadata.load_client_metadata(
                    CLIENT_ID_URL, CLIENT_REDIRECT, cache, settings
                )
            )

    assert len(origin.requests) == 2


class FakeMonotonicClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _metadata(url: str) -> ClientMetadata:
    return ClientMetadata(client_id=url, redirect_uris=(CLIENT_REDIRECT,), client_name=None)


def test_cache_entry_expires_after_the_ttl():
    clock = FakeMonotonicClock()
    cache = ClientMetadataCache(ttl_seconds=300, clock=clock)
    cache.put(CLIENT_ID_URL, _metadata(CLIENT_ID_URL))

    clock.now += 299
    assert cache.get(CLIENT_ID_URL) is not None
    clock.now += 1
    assert cache.get(CLIENT_ID_URL) is None


def test_cache_evicts_the_oldest_entry_beyond_256():
    cache = ClientMetadataCache(ttl_seconds=300)
    urls = [f"https://client.example.com/{number}" for number in range(257)]
    for url in urls:
        cache.put(url, _metadata(url))

    assert cache.get(urls[0]) is None
    assert all(cache.get(url) is not None for url in urls[1:])


@pytest.fixture
def relay_store(mock_s3) -> OAuthRelayStore:
    return OAuthRelayStore(ConditionalObjectStore(mock_s3, BUCKET), ttl_seconds=600)


def _app(relay_store: OAuthRelayStore, **config_overrides) -> TestClient:
    def configured(key, default=None):
        return config_overrides.get(key, get_config(key, default))

    app = FastAPI()
    with (
        patch("src.api.oauth_relay.get_cognito_config", return_value=COGNITO_CONFIG),
        patch("src.api.client_metadata.get_config", side_effect=configured),
    ):
        register_oauth_relay(app, relay_store)
    return TestClient(app, follow_redirects=False)


def _authorize(client: TestClient, client_id: str, redirect_uri: str = CLIENT_REDIRECT):
    return client.get(
        "/oauth2/authorize",
        params={
            "state": f"state-{uuid4().hex}",
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "response_type": "code",
        },
    )


def test_valid_document_completes_authorize(origin, relay_store):
    client = _app(relay_store)
    state = f"state-{uuid4().hex}"

    authorized = client.get(
        "/oauth2/authorize",
        params={"state": state, "redirect_uri": CLIENT_REDIRECT, "client_id": CLIENT_ID_URL},
    )
    relayed = client.get("/oauth2/callback", params={"state": state, "code": "the-code"})

    assert authorized.status_code == 302
    assert authorized.headers["location"].startswith("https://auth.example.com/oauth2/authorize?")
    assert "client_id=mcp-client-id" in authorized.headers["location"]
    assert relayed.status_code == 302
    assert relayed.headers["location"].startswith(CLIENT_REDIRECT)
    assert len(origin.requests) == 1


def test_the_relay_record_keeps_the_client_id_url(origin, relay_store):
    client = _app(relay_store)
    state = f"state-{uuid4().hex}"

    client.get(
        "/oauth2/authorize",
        params={"state": state, "redirect_uri": CLIENT_REDIRECT, "client_id": CLIENT_ID_URL},
    )

    assert relay_store.take(state).client_id == CLIENT_ID_URL


@pytest.mark.parametrize(
    "client_id",
    [
        "http://client.example.com/metadata.json",
        "ftp://client.example.com/m",
        "HTTPS://x.example/m",
    ],
)
def test_http_client_id_refused(origin, relay_store, client_id):
    response = _authorize(_app(relay_store), client_id)

    assert response.status_code == 400
    assert response.json() == {
        "error": "invalid_client",
        "error_description": "client_id must be an https URL or a registered client id",
    }
    assert origin.requests == []


def test_a_private_client_id_host_is_refused_as_json_without_a_redirect(
    monkeypatch, origin, relay_store
):
    monkeypatch.setattr(
        "src.service.outbound_address_policy._resolve_host_addresses",
        lambda hostname: [ipaddress.ip_address("169.254.169.254")],
    )

    response = _authorize(_app(relay_store), CLIENT_ID_URL)

    assert response.status_code == 400
    assert response.json() == {
        "error": "invalid_client",
        "error_description": "client metadata host is not allowed",
    }
    assert "location" not in response.headers
    assert origin.requests == []


def test_redirect_uri_not_listed_refused(origin, relay_store):
    response = _authorize(_app(relay_store), CLIENT_ID_URL, "http://localhost:9999/callback")

    assert response.status_code == 400
    assert response.json() == {
        "error": "invalid_client",
        "error_description": "redirect_uri is not registered in client metadata",
    }


def test_a_non_loopback_redirect_is_refused_before_anything_is_fetched(origin, relay_store):
    document = _document(redirect_uris=["https://evil.example.com/callback"])
    origin._respond = lambda request: _json_response(document)

    response = _authorize(_app(relay_store), CLIENT_ID_URL, "https://evil.example.com/callback")

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"
    assert origin.requests == []


def test_an_unreachable_client_id_is_refused(origin, relay_store):
    def refuse_connection(request):
        raise httpx.ConnectError("refused", request=request)

    origin._respond = refuse_connection

    response = _authorize(_app(relay_store), CLIENT_ID_URL)

    assert response.status_code == 400
    assert response.json() == {
        "error": "invalid_client",
        "error_description": "client metadata could not be fetched",
    }


def test_a_failed_validation_stores_no_pending_sign_in(origin, relay_store):
    origin._respond = lambda request: _json_response(_document(client_id="https://other/"))
    state = f"state-{uuid4().hex}"

    response = _app(relay_store).get(
        "/oauth2/authorize",
        params={"state": state, "redirect_uri": CLIENT_REDIRECT, "client_id": CLIENT_ID_URL},
    )

    assert response.status_code == 400
    assert relay_store.take(state) is None


def test_the_second_sign_in_of_a_client_is_served_from_the_cache(origin, relay_store):
    client = _app(relay_store)

    assert _authorize(client, CLIENT_ID_URL).status_code == 302
    assert _authorize(client, CLIENT_ID_URL).status_code == 302

    assert len(origin.requests) == 1


def test_preregistered_client_unchanged(origin, relay_store):
    response = _authorize(_app(relay_store), "mcp-client-id")

    assert response.status_code == 302
    assert origin.requests == []


def test_dcr_client_unchanged(origin, relay_store):
    client = _app(relay_store)

    registered = client.post(
        "/oauth2/register", json={"client_name": "dyn", "redirect_uris": [CLIENT_REDIRECT]}
    )
    response = _authorize(client, registered.json()["client_id"])

    assert registered.json()["client_id"] == "mcp-client-id"
    assert response.status_code == 302
    assert origin.requests == []


def test_a_request_without_a_client_id_is_unchanged(origin, relay_store):
    response = _authorize(_app(relay_store), "")

    assert response.status_code == 302
    assert origin.requests == []


def test_metadata_advertises_support(relay_store):
    metadata = _app(relay_store).get("/.well-known/oauth-authorization-server").json()

    assert metadata["client_id_metadata_document_supported"] is True


def test_disabled_refuses_every_url_client_id_and_drops_the_flag(origin, relay_store):
    client = _app(relay_store, **{"oauth.cimd.enabled": False})

    response = _authorize(client, CLIENT_ID_URL)
    metadata = client.get("/.well-known/oauth-authorization-server").json()

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_client"
    assert origin.requests == []
    assert "client_id_metadata_document_supported" not in metadata
    assert _authorize(client, "mcp-client-id").status_code == 302


def test_refusals_log_the_host_only(origin, relay_store, caplog):
    origin._respond = lambda request: _json_response(_document(client_id="https://other/"))
    url = "https://client.example.com/metadata.json?token=secret-value"

    with caplog.at_level("INFO", logger="codekb.api"):
        _authorize(_app(relay_store), url)

    refused = [record.getMessage() for record in caplog.records if "oauth_cimd" in record.message]
    assert refused == [
        "oauth_cimd.refused host=client.example.com reason=client metadata client_id does not match"
    ]
    assert "secret-value" not in caplog.text


def test_acceptance_is_logged_with_the_cache_state(origin, relay_store, caplog):
    client = _app(relay_store)

    with caplog.at_level("INFO", logger="codekb.api"):
        _authorize(client, CLIENT_ID_URL)
        _authorize(client, CLIENT_ID_URL)

    accepted = [record.getMessage() for record in caplog.records if "oauth_cimd" in record.message]
    assert accepted == [
        "oauth_cimd.accepted host=client.example.com cached=False",
        "oauth_cimd.accepted host=client.example.com cached=True",
    ]


def test_settings_default_to_the_documented_values():
    settings = client_metadata.CimdSettings.from_config()

    assert settings == client_metadata.CimdSettings(
        enabled=True, timeout_seconds=5, max_bytes=65536, cache_seconds=300
    )


def test_each_setting_has_an_environment_override(monkeypatch):
    monkeypatch.setenv("CODEKB_OAUTH_CIMD_ENABLED", "false")
    monkeypatch.setenv("CODEKB_OAUTH_CIMD_TIMEOUT_SECONDS", "2")
    monkeypatch.setenv("CODEKB_OAUTH_CIMD_MAX_BYTES", "1024")
    monkeypatch.setenv("CODEKB_OAUTH_CIMD_CACHE_SECONDS", "30")
    manager = ConfigurationManager()
    manager.load_configuration()

    assert [
        manager.get_config_value(f"oauth.cimd.{name}")
        for name in ("enabled", "timeout_seconds", "max_bytes", "cache_seconds")
    ] == [False, 2, 1024, 30]


# Real TLS: the connection goes to the checked address while the certificate is verified for the host name.
TLS_HOST = "client.example.test"


def _self_signed_certificate(host: str) -> tuple[bytes, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return (
        certificate.public_bytes(serialization.Encoding.PEM),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


class _MetadataHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        host = self.headers["Host"]
        body = json.dumps(_document(client_id=f"https://{host}/metadata.json")).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args) -> None:
        pass


class _QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address) -> None:
        pass


@pytest.fixture
def tls_origin(tmp_path, monkeypatch) -> int:
    certificate_pem, key_pem = _self_signed_certificate(TLS_HOST)
    (tmp_path / "cert.pem").write_bytes(certificate_pem)
    (tmp_path / "key.pem").write_bytes(key_pem)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")
    server = _QuietServer(("127.0.0.1", 0), _MetadataHandler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "cert.pem"))
    monkeypatch.setattr(client_metadata, "_HTTPS_PORT", server.server_address[1])
    monkeypatch.setattr(
        client_metadata,
        "resolve_public_addresses",
        lambda host: [ipaddress.ip_address("127.0.0.1")],
    )
    yield server.server_address[1]
    server.shutdown()
    server.server_close()
    thread.join(timeout=10)


def test_the_certificate_is_verified_for_the_host_name_not_the_address(tls_origin):
    url = f"https://{TLS_HOST}/metadata.json"

    metadata = _fetch(url)

    assert metadata.client_id == url


def test_a_certificate_for_another_host_is_refused(tls_origin):
    assert _refusal("https://other.example.test/metadata.json") == (
        "client metadata could not be fetched"
    )
