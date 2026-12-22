import asyncio
import base64
import hashlib
import json
import stat
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from codekb_cli import auth
from codekb_cli.credentials import StoredToken, config_dir, load_token, save_token
from codekb_cli.errors import CliError

from .conftest import SERVER_URL

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


class FakeAuthorizationServer:
    """The server's OAuth endpoints, as an httpx transport that records what it was sent."""

    def __init__(self, *, supports_client_id_documents: bool = False, token_status: int = 200):
        self.requests: list[httpx.Request] = []
        self.supports_client_id_documents = supports_client_id_documents
        self.token_status = token_status
        self.token_form: dict[str, str] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/.well-known/oauth-authorization-server":
            metadata = {
                "authorization_endpoint": f"{SERVER_URL}/oauth2/authorize",
                "token_endpoint": f"{SERVER_URL}/oauth2/token",
                "registration_endpoint": f"{SERVER_URL}/oauth2/register",
            }
            if self.supports_client_id_documents:
                metadata["client_id_metadata_document_supported"] = True
            return httpx.Response(200, json=metadata)
        if path == "/oauth2/register":
            return httpx.Response(200, json={"client_id": "registered-client"})
        if path == "/oauth2/token":
            self.token_form = {
                name: values[0] for name, values in parse_qs(request.content.decode()).items()
            }
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant"})
            return httpx.Response(
                200,
                json={
                    "access_token": "new-access",
                    "refresh_token": "new-refresh",
                    "expires_in": 3600,
                },
            )
        return httpx.Response(404)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]


class BrowserStub:
    """Plays the browser: reads the authorize URL and calls the loopback redirect."""

    def __init__(self, *, state_override: str | None = None, error: str | None = None):
        self.authorize_url = ""
        self.state_override = state_override
        self.error = error
        self._calls: list[asyncio.Task] = []

    def __call__(self, authorize_url: str) -> bool:
        self.authorize_url = authorize_url
        query = {
            name: values[0] for name, values in parse_qs(urlsplit(authorize_url).query).items()
        }
        answer = {"state": self.state_override or query["state"]}
        answer.update({"error": self.error} if self.error else {"code": "the-code"})
        redirect = query["redirect_uri"]
        self._calls.append(asyncio.get_running_loop().create_task(self._visit(redirect, answer)))
        return True

    async def _visit(self, redirect: str, answer: dict[str, str]) -> None:
        async with httpx.AsyncClient() as client:
            await client.get(redirect, params=answer)

    @property
    def query(self) -> dict[str, str]:
        return {
            name: values[0] for name, values in parse_qs(urlsplit(self.authorize_url).query).items()
        }


async def sign_in(server, browser, client_id_url=None):
    await auth.login(
        SERVER_URL,
        client_id_url=client_id_url,
        open_browser=browser,
        announce=lambda message: None,
        transport=server.transport,
        now=lambda: NOW,
    )


def test_pkce_s256_challenge_matches_verifier():
    verifier, challenge = auth.create_pkce_pair()
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    assert challenge == expected.decode()
    assert 43 <= len(verifier) <= 128
    assert auth.create_pkce_pair()[0] != verifier


async def test_login_exchanges_the_code_with_the_matching_verifier():
    server, browser = FakeAuthorizationServer(), BrowserStub()
    await sign_in(server, browser)
    query = browser.query
    assert query["code_challenge_method"] == "S256"
    assert query["client_id"] == "registered-client"
    assert query["redirect_uri"].startswith("http://127.0.0.1:")
    verifier = server.token_form["code_verifier"]
    digest = hashlib.sha256(verifier.encode()).digest()
    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == query["code_challenge"]
    assert server.token_form["code"] == "the-code"
    assert server.token_form["redirect_uri"] == query["redirect_uri"]
    stored = load_token(SERVER_URL)
    assert (stored.access_token, stored.refresh_token) == ("new-access", "new-refresh")
    assert stored.expires_at == NOW + timedelta(seconds=3600)


async def test_credentials_file_mode_0600():
    await sign_in(FakeAuthorizationServer(), BrowserStub())
    file_mode = stat.S_IMODE((config_dir() / "credentials.json").stat().st_mode)
    directory_mode = stat.S_IMODE(config_dir().stat().st_mode)
    assert (file_mode, directory_mode) == (0o600, 0o700)


async def test_state_mismatch_rejected():
    server = FakeAuthorizationServer()
    with pytest.raises(CliError) as refused:
        await sign_in(server, BrowserStub(state_override="forged"))
    assert refused.value.code == 2
    assert "/oauth2/token" not in server.paths()
    assert load_token(SERVER_URL) is None


async def test_authorization_error_from_the_browser_is_exit_2():
    with pytest.raises(CliError) as refused:
        await sign_in(FakeAuthorizationServer(), BrowserStub(error="access_denied"))
    assert refused.value.code == 2
    assert "access_denied" in refused.value.message


async def test_waiting_for_the_browser_times_out_with_exit_2(monkeypatch):
    monkeypatch.setattr(auth, "CALLBACK_WAIT_SECONDS", 0.05)
    with pytest.raises(CliError) as refused:
        await sign_in(FakeAuthorizationServer(), lambda url: True)
    assert refused.value.code == 2


async def test_token_endpoint_refusal_is_exit_2_and_stores_nothing():
    with pytest.raises(CliError) as refused:
        await sign_in(FakeAuthorizationServer(token_status=400), BrowserStub())
    assert refused.value.code == 2
    assert load_token(SERVER_URL) is None


async def test_client_id_document_url_is_used_when_the_server_supports_it():
    server, browser = FakeAuthorizationServer(supports_client_id_documents=True), BrowserStub()
    await sign_in(server, browser, client_id_url="https://cli.example.com/client.json")
    assert browser.query["client_id"] == "https://cli.example.com/client.json"
    assert "/oauth2/register" not in server.paths()


async def test_client_id_document_url_refused_when_the_server_lacks_support():
    with pytest.raises(CliError) as refused:
        await sign_in(
            FakeAuthorizationServer(), BrowserStub(), "https://cli.example.com/client.json"
        )
    assert refused.value.code == 1


async def test_login_prints_the_url_when_no_browser_opens():
    announced: list[str] = []
    server = FakeAuthorizationServer()
    browser = BrowserStub()

    def no_browser(url: str) -> bool:
        browser(url)
        return False

    await auth.login(
        SERVER_URL,
        client_id_url=None,
        open_browser=no_browser,
        announce=announced.append,
        transport=server.transport,
        now=lambda: NOW,
    )
    assert browser.authorize_url in announced[0]


def stored(expires_in_seconds: int, refresh_token: str | None = "old-refresh") -> StoredToken:
    return StoredToken(
        "client", "old-access", refresh_token, NOW + timedelta(seconds=expires_in_seconds)
    )


async def token_for(server):
    return await auth.access_token_for(SERVER_URL, transport=server.transport, now=lambda: NOW)


async def test_token_valid_for_more_than_a_minute_is_used_as_is():
    save_token(SERVER_URL, stored(600))
    server = FakeAuthorizationServer()
    assert await token_for(server) == "old-access"
    assert server.requests == []


async def test_refresh_before_expiry():
    save_token(SERVER_URL, stored(30))
    server = FakeAuthorizationServer()
    assert await token_for(server) == "new-access"
    assert server.token_form["grant_type"] == "refresh_token"
    assert server.token_form["refresh_token"] == "old-refresh"
    assert load_token(SERVER_URL).access_token == "new-access"


async def test_refresh_keeps_the_old_refresh_token_when_the_server_sends_none():
    save_token(SERVER_URL, stored(30))
    server = FakeAuthorizationServer()
    original = server.handler

    def without_refresh_token(request: httpx.Request) -> httpx.Response:
        response = original(request)
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "new-access", "expires_in": 60})
        return response

    server.handler = without_refresh_token
    await token_for(server)
    assert load_token(SERVER_URL).refresh_token == "old-refresh"


async def test_refresh_failure_is_exit_2_with_login_hint():
    save_token(SERVER_URL, stored(30))
    with pytest.raises(CliError) as refused:
        await token_for(FakeAuthorizationServer(token_status=400))
    assert refused.value.code == 2
    assert "Run codekb login" in refused.value.message


async def test_expired_token_without_refresh_token_is_exit_2():
    save_token(SERVER_URL, stored(-10, refresh_token=None))
    with pytest.raises(CliError) as refused:
        await token_for(FakeAuthorizationServer())
    assert refused.value.code == 2


async def test_unreachable_server_during_login_is_exit_3():
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(CliError) as failed:
        await auth.login(
            SERVER_URL,
            client_id_url=None,
            open_browser=lambda url: True,
            announce=lambda message: None,
            transport=httpx.MockTransport(unreachable),
            now=lambda: NOW,
        )
    assert failed.value.code == 3


@pytest.mark.parametrize(
    "url", ["https://codekb.example.com", "http://localhost:8000", "http://127.0.0.1:8000/"]
)
def test_server_urls_that_are_accepted(url):
    assert auth.validate_server_url(url) == url.rstrip("/")


@pytest.mark.parametrize("url", ["http://codekb.example.com", "ftp://x", "codekb.example.com", ""])
def test_server_urls_that_are_refused(url):
    with pytest.raises(CliError) as refused:
        auth.validate_server_url(url)
    assert (refused.value.code, refused.value.message) == (1, "Use an https URL")


def test_saving_a_token_leaves_only_the_credentials_file(tmp_path):
    save_token(SERVER_URL, stored(600))
    document = json.loads((config_dir() / "credentials.json").read_text())
    assert document["servers"][SERVER_URL]["access_token"] == "old-access"
    assert [path.name for path in config_dir().iterdir()] == ["credentials.json"]
