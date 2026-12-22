import asyncio
import base64
import hashlib
import hmac
import os
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .credentials import StoredToken, load_token, save_token
from .errors import EXIT_AUTHENTICATION, EXIT_SERVER, EXIT_USAGE, CliError
from .http_client import new_http_client

CALLBACK_WAIT_SECONDS = 300
REFRESH_MARGIN = timedelta(seconds=60)
SCOPES = "openid email profile"
LOGIN_HINT = "Run codekb login"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
CALLBACK_PAGE = b"<html><body>Signed in to codekb. You can close this window.</body></html>"


@dataclass(frozen=True)
class CallbackResult:
    code: str | None
    state: str | None
    error: str | None


def validate_server_url(url: str) -> str:
    """Return the url without a trailing slash; only https, or http for localhost, is accepted."""
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return url.rstrip("/")
    if parts.scheme == "http" and parts.hostname in LOCAL_HOSTS:
        return url.rstrip("/")
    raise CliError(EXIT_USAGE, "Use an https URL")


def create_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class LoopbackListener:
    """Receives one OAuth redirect on 127.0.0.1 and answers it with a short page."""

    def __init__(self) -> None:
        self._result: asyncio.Future[CallbackResult] = asyncio.get_running_loop().create_future()
        self._server: asyncio.Server | None = None
        self.redirect_uri = ""

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.redirect_uri = f"http://127.0.0.1:{port}/callback"

    async def wait_for_callback(self, timeout_seconds: float) -> CallbackResult:
        try:
            return await asyncio.wait_for(self._result, timeout_seconds)
        except TimeoutError:
            raise CliError(EXIT_AUTHENTICATION, "Timed out waiting for the browser sign-in")

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = (await reader.readline()).decode("latin-1")
            target = request_line.split(" ")[1] if request_line.count(" ") >= 2 else ""
            parts = urlsplit(target)
            if parts.path == "/callback":
                query = {name: values[0] for name, values in parse_qs(parts.query).items()}
                if not self._result.done():
                    self._result.set_result(
                        CallbackResult(query.get("code"), query.get("state"), query.get("error"))
                    )
                status, body = "200 OK", CALLBACK_PAGE
            else:
                status, body = "404 Not Found", b""
            writer.write(
                f"HTTP/1.1 {status}\r\nContent-Type: text/html\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                + body
            )
            await writer.drain()
        finally:
            writer.close()


async def _fetch_server_metadata(client: httpx.AsyncClient, server_url: str) -> dict:
    response = await _send(client, "GET", f"{server_url}/.well-known/oauth-authorization-server")
    if response.status_code != 200:
        raise CliError(EXIT_SERVER, f"Sign-in discovery failed with status {response.status_code}")
    return response.json()


async def _send(client: httpx.AsyncClient, method: str, url: str, **kwargs) -> httpx.Response:
    try:
        return await client.request(method, url, **kwargs)
    except httpx.HTTPError as error:
        raise CliError(EXIT_SERVER, f"Cannot reach {url}: {type(error).__name__}")


async def _resolve_client_id(
    client: httpx.AsyncClient, metadata: dict, redirect_uri: str, client_id_url: str | None
) -> str:
    if client_id_url:
        if not client_id_url.startswith("https://"):
            raise CliError(EXIT_USAGE, "--client-id-url must be an https URL")
        if not metadata.get("client_id_metadata_document_supported"):
            raise CliError(EXIT_USAGE, "This server does not accept Client ID Metadata Documents")
        return client_id_url
    response = await _send(
        client,
        "POST",
        metadata["registration_endpoint"],
        json={"client_name": "codekb-cli", "redirect_uris": [redirect_uri]},
    )
    if response.status_code not in (200, 201):
        raise CliError(
            EXIT_SERVER, f"Client registration failed with status {response.status_code}"
        )
    return response.json()["client_id"]


def _token_from_response(
    response: httpx.Response, client_id: str, fallback_refresh_token: str | None, now: datetime
) -> StoredToken:
    if response.status_code != 200:
        error_code = _oauth_error_code(response)
        raise CliError(EXIT_AUTHENTICATION, f"Token request refused ({error_code}). {LOGIN_HINT}")
    body = response.json()
    return StoredToken(
        client_id=client_id,
        access_token=body["access_token"],
        refresh_token=body.get("refresh_token", fallback_refresh_token),
        expires_at=now + timedelta(seconds=int(body.get("expires_in", 3600))),
    )


def _oauth_error_code(response: httpx.Response) -> str:
    try:
        return str(response.json().get("error", response.status_code))
    except ValueError:
        return str(response.status_code)


async def login(
    server_url: str,
    *,
    client_id_url: str | None,
    open_browser: Callable[[str], bool],
    announce: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
    now: Callable[[], datetime],
) -> None:
    server_url = validate_server_url(server_url)
    listener = LoopbackListener()
    await listener.start()
    try:
        async with new_http_client(transport=transport) as client:
            metadata = await _fetch_server_metadata(client, server_url)
            client_id = await _resolve_client_id(
                client, metadata, listener.redirect_uri, client_id_url
            )
            verifier, challenge = create_pkce_pair()
            state = secrets.token_urlsafe(32)
            authorize_url = (
                metadata["authorization_endpoint"]
                + "?"
                + urlencode(
                    {
                        "response_type": "code",
                        "client_id": client_id,
                        "redirect_uri": listener.redirect_uri,
                        "scope": SCOPES,
                        "state": state,
                        "code_challenge": challenge,
                        "code_challenge_method": "S256",
                    }
                )
            )
            if not open_browser(authorize_url):
                announce(f"Open this URL in a browser to sign in:\n{authorize_url}")
            callback = await listener.wait_for_callback(CALLBACK_WAIT_SECONDS)
            code = _checked_authorization_code(callback, state)
            response = await _send(
                client,
                "POST",
                metadata["token_endpoint"],
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "code_verifier": verifier,
                    "redirect_uri": listener.redirect_uri,
                    "client_id": client_id,
                },
            )
            token = _token_from_response(response, client_id, None, now())
    finally:
        await listener.close()
    save_token(server_url, token, make_default=True)


def _checked_authorization_code(callback: CallbackResult, expected_state: str) -> str:
    if callback.error:
        raise CliError(EXIT_AUTHENTICATION, f"Sign-in refused ({callback.error})")
    if not callback.state or not hmac.compare_digest(callback.state, expected_state):
        raise CliError(EXIT_AUTHENTICATION, "Sign-in answer did not match this request (state)")
    if not callback.code:
        raise CliError(EXIT_AUTHENTICATION, "Sign-in answer carried no authorization code")
    return callback.code


async def access_token_for(
    server_url: str, *, transport: httpx.AsyncBaseTransport | None, now: Callable[[], datetime]
) -> str:
    """The token to send: CODEKB_TOKEN as is, else the cached one, refreshed when about to expire."""
    ci_token = os.environ.get("CODEKB_TOKEN")
    if ci_token:
        return ci_token
    stored = load_token(server_url)
    if stored is None:
        raise CliError(EXIT_AUTHENTICATION, f"Not signed in. {LOGIN_HINT}")
    if stored.expires_at - now() > REFRESH_MARGIN:
        return stored.access_token
    refreshed = await _refresh(server_url, stored, transport, now)
    save_token(server_url, refreshed)
    return refreshed.access_token


async def _refresh(
    server_url: str,
    stored: StoredToken,
    transport: httpx.AsyncBaseTransport | None,
    now: Callable[[], datetime],
) -> StoredToken:
    if not stored.refresh_token:
        raise CliError(EXIT_AUTHENTICATION, f"Session expired. {LOGIN_HINT}")
    async with new_http_client(transport=transport) as client:
        metadata = await _fetch_server_metadata(client, server_url)
        response = await _send(
            client,
            "POST",
            metadata["token_endpoint"],
            data={
                "grant_type": "refresh_token",
                "refresh_token": stored.refresh_token,
                "client_id": stored.client_id,
            },
        )
    return _token_from_response(response, stored.client_id, stored.refresh_token, now())
