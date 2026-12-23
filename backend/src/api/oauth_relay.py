"""MCP OAuth relay endpoints (MCP spec compliance).

MCP clients expect the authorization server to support Dynamic Client Registration
(RFC 7591). Cognito does not, so CodeKB acts as the authorization server itself and
proxies authorize and token requests to Cognito, injecting the pre-registered MCP client_id.
"""

import asyncio
import logging
import re
from functools import cache
from urllib.parse import parse_qs, urlencode
from urllib.parse import urlparse as _urlparse

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from ..core.config import get_config
from ..persistence.conditional_store import ConditionalStoreError
from ..persistence.oauth_relay_store import OAuthRelayStore, relay_ref
from ..service.codekb_service import CodeKBService
from .auth import get_cognito_config
from .client_metadata import (
    REASON_NOT_ACCEPTED,
    REASON_NOT_HTTPS,
    CimdSettings,
    ClientMetadataCache,
    ClientMetadataError,
    load_client_metadata,
    names_a_url,
)

logger = logging.getLogger("codekb.api")

_TOKEN_PROXY_TIMEOUT_SECONDS = 10.0

# Only loopback callbacks are permitted. Supporting a remote (non-loopback) MCP client
# would need a host allowlist (e.g. from CODEKB_OAUTH_ALLOWED_REDIRECT_HOSTS) rather than
# relaxing this check unconditionally.
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _is_redirect_allowed(redirect_uri: str) -> bool:
    """Check whether a redirect_uri targets a permitted host.

    Only loopback destinations are allowed:
    - Loopback over http or https is permitted (local MCP clients).
    - Everything else is rejected.
    """
    if not redirect_uri:
        return False
    parsed = _urlparse(redirect_uri)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()

    if not host:
        return False
    if scheme not in ("http", "https"):
        return False

    return host in _LOOPBACK_HOSTS


def _trusted_request_hosts() -> frozenset[str]:
    """Loopback hosts plus any configured via CODEKB_TRUSTED_HOSTS."""
    extra = get_config("security.trusted_hosts", "")
    hosts = {h.strip().lower() for h in re.split(r"[,\s]+", extra) if h.strip()}
    return frozenset(_LOOPBACK_HOSTS | hosts)


def _safe_base_url(request: Request, public_base: str | None) -> str:
    """Resolve the base URL from the configured public base or an allowlisted
    Host, never from an arbitrary Host header."""
    if public_base:
        return public_base
    parsed = _urlparse(f"//{(request.headers.get('host', '') or '').strip()}")
    hostname = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError:
        return "https://localhost"
    for trusted in _trusted_request_hosts():
        if trusted == hostname:
            host_part = f"[{trusted}]" if ":" in trusted else trusted
            scheme = "http" if trusted in _LOOPBACK_HOSTS else "https"
            base = f"{scheme}://{host_part}"
            if port is not None:
                base = base + ":" + str(port)
            return base
    return "https://localhost"


@cache
def _service_relay_store() -> OAuthRelayStore:
    return OAuthRelayStore.from_config(CodeKBService.instance().kb_manager)


def register_oauth_relay(app: FastAPI, relay_store: OAuthRelayStore | None = None) -> None:
    """Add the relay endpoints to ``app``. Pending sign-ins live in ``relay_store``, by default
    the one on the service's knowledge-base bucket."""
    _oauth_cfg = get_cognito_config()
    _cognito_domain = _oauth_cfg["domain_url"]
    _mcp_client_id = _oauth_cfg["mcp_client_id"]
    _public_base = _oauth_cfg["public_base_url"]
    _cognito_region = _oauth_cfg["region"]
    _cognito_pool_id = _oauth_cfg["user_pool_id"]
    _idp_name = _oauth_cfg["idp_name"]
    cimd_settings = CimdSettings.from_config()
    cimd_cache = ClientMetadataCache(cimd_settings.cache_seconds)

    # The authorize proxy saves the MCP client's redirect_uri under the OAuth state, rewrites
    # redirect_uri to our own /oauth2/callback, and forwards to Cognito. When Cognito redirects
    # back to /oauth2/callback, we look up the original redirect_uri and relay the auth code
    # there. This avoids the redirect_mismatch problem since Cognito only ever sees our single
    # known callback URL. The record is in the KB bucket, so any replica can take it.
    def pending_sign_ins() -> OAuthRelayStore:
        return relay_store or _service_relay_store()

    def invalid_client(reason: str) -> JSONResponse:
        # Returned, never redirected: the redirect_uri is not yet trusted.
        return JSONResponse(
            status_code=400, content={"error": "invalid_client", "error_description": reason}
        )

    def store_unavailable() -> JSONResponse:
        return JSONResponse(status_code=503, content={"error": "temporarily_unavailable"})

    @app.get("/.well-known/oauth-protected-resource", include_in_schema=False)
    async def oauth_protected_resource(request: Request):
        """RFC 9728 Protected Resource Metadata — points to ourselves as the auth server."""
        base_url = _safe_base_url(request, _public_base)
        return JSONResponse(
            {
                "resource": f"{base_url}/mcp/mcp",
                "authorization_servers": [base_url],
                "scopes_supported": ["openid", "email", "profile"],
                "bearer_methods_supported": ["header"],
            }
        )

    @app.get("/.well-known/oauth-authorization-server", include_in_schema=False)
    async def oauth_authorization_server(request: Request):
        """OAuth 2.0 Authorization Server Metadata (RFC 8414)."""
        base_url = _safe_base_url(request, _public_base)
        metadata = {
            "issuer": base_url,
            "authorization_endpoint": f"{base_url}/oauth2/authorize",
            "token_endpoint": f"{base_url}/oauth2/token",
            "registration_endpoint": f"{base_url}/oauth2/register",
            "jwks_uri": f"https://cognito-idp.{_cognito_region}.amazonaws.com/{_cognito_pool_id}/.well-known/jwks.json",
            "scopes_supported": ["openid", "email", "profile"],
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
        }
        if cimd_settings.enabled:
            metadata["client_id_metadata_document_supported"] = True
        return JSONResponse(metadata)

    @app.post("/oauth2/register", include_in_schema=False)
    async def oauth2_register(request: Request):
        """Dynamic Client Registration (RFC 7591) — returns the pre-registered MCP client_id."""
        body = await request.json()
        return JSONResponse(
            {
                "client_id": _mcp_client_id,
                "client_name": body.get("client_name", "mcp-client"),
                "redirect_uris": body.get("redirect_uris", []),
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            }
        )

    @app.get("/oauth2/authorize", include_in_schema=False)
    async def oauth2_authorize(request: Request):
        """Proxy authorize to Cognito — rewrites redirect_uri to our callback relay."""
        params = dict(request.query_params)
        original_redirect = params.get("redirect_uri", "")
        state = params.get("state", "")
        logger.warning(
            f"MCP OAuth authorize — redirect_uri={original_redirect}, relay_ref={relay_ref(state)}"
        )

        # Validate redirect_uri before accepting it
        if not _is_redirect_allowed(original_redirect):
            logger.error(
                f"MCP OAuth authorize — rejected redirect_uri={original_redirect} "
                "(not a loopback callback)"
            )
            return JSONResponse(
                status_code=400,
                content={
                    "error": "invalid_redirect_uri",
                    "message": "The redirect_uri is not permitted. "
                    "Only loopback (localhost) callback addresses are accepted.",
                },
            )

        client_id = params.get("client_id", "")
        if names_a_url(client_id):
            if not client_id.startswith("https://"):
                return invalid_client(REASON_NOT_HTTPS)
            if not cimd_settings.enabled:
                return invalid_client(REASON_NOT_ACCEPTED)
            try:
                await load_client_metadata(client_id, original_redirect, cimd_cache, cimd_settings)
            except ClientMetadataError as refused:
                return invalid_client(refused.reason)

        # Save the MCP client's original redirect_uri so /oauth2/callback can relay.
        if state:
            try:
                saved = await asyncio.to_thread(
                    pending_sign_ins().create, state, original_redirect, client_id
                )
            except ConditionalStoreError:
                logger.error("MCP OAuth authorize — relay store unavailable", exc_info=True)
                return store_unavailable()
            if not saved:
                return JSONResponse(
                    status_code=400,
                    content={
                        "error": "invalid_request",
                        "error_description": "state is already in use",
                    },
                )

        # Rewrite redirect_uri to our own callback endpoint
        base_url = _safe_base_url(request, _public_base)
        params["redirect_uri"] = f"{base_url}/oauth2/callback"
        params["client_id"] = _mcp_client_id
        if _idp_name:
            params["identity_provider"] = _idp_name

        cognito_url = f"{_cognito_domain}/oauth2/authorize"
        qs = urlencode(params)
        target = f"{cognito_url}?{qs}"
        logger.warning(
            f"MCP OAuth authorize — redirecting to Cognito (rewritten redirect_uri={params['redirect_uri']})"
        )
        return Response(status_code=302, headers={"Location": target})

    @app.get("/oauth2/callback", include_in_schema=False)
    async def oauth2_callback(request: Request):
        """Callback relay — Cognito redirects here, we relay auth code to MCP client."""
        params = dict(request.query_params)
        state = params.get("state", "")
        code = params.get("code", "")
        error = params.get("error", "")

        logger.warning(
            f"MCP OAuth callback — relay_ref={relay_ref(state)}, code={'present' if code else 'MISSING'}, error={error or 'none'}"
        )

        # Look up the original redirect_uri
        try:
            pending = await asyncio.to_thread(pending_sign_ins().take, state) if state else None
        except ConditionalStoreError:
            logger.error("MCP OAuth callback — relay store unavailable", exc_info=True)
            return store_unavailable()
        if pending is None:
            logger.error(
                f"MCP OAuth callback — no pending redirect for relay_ref={relay_ref(state)}"
            )
            return JSONResponse(
                status_code=400,
                content={
                    "error": "invalid_state",
                    "message": "No pending authorization for this state",
                },
            )

        # Relay all query params (code, state, error, etc.) to the MCP client's redirect_uri
        original_redirect = pending.redirect_uri
        relay_qs = urlencode(params)
        separator = "&" if "?" in original_redirect else "?"
        relay_url = f"{original_redirect}{separator}{relay_qs}"
        logger.warning(f"MCP OAuth callback — relaying to {original_redirect}")
        return Response(status_code=302, headers={"Location": relay_url})

    @app.post("/oauth2/token", include_in_schema=False)
    async def oauth2_token(request: Request):
        """Proxy token exchange to Cognito, injecting the correct client_id and redirect_uri."""
        body = await request.body()
        parsed = parse_qs(body.decode(), keep_blank_values=True)
        params = {k: v[0] for k, v in parsed.items()}
        logger.warning(
            f"MCP OAuth token — grant_type={params.get('grant_type', 'unknown')}, "
            f"params={list(params.keys())}"
        )

        # Replace client_id with our MCP app client
        params["client_id"] = _mcp_client_id

        # Rewrite redirect_uri to match what we told Cognito during authorize
        # (MCP client sends its localhost redirect_uri, but Cognito expects ours)
        base_url = _public_base or "https://localhost"
        params["redirect_uri"] = f"{base_url}/oauth2/callback"

        form_body = urlencode(params)
        logger.warning(
            f"MCP OAuth token — proxying to Cognito (redirect_uri={params['redirect_uri']})"
        )

        async with httpx.AsyncClient(timeout=_TOKEN_PROXY_TIMEOUT_SECONDS) as client:
            resp = await client.post(
                f"{_cognito_domain}/oauth2/token",
                content=form_body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        logger.warning(f"MCP OAuth token — Cognito response: {resp.status_code}")
        if resp.status_code != 200:
            # Log only the OAuth error code, never the raw body (it can echo
            # back submitted tokens/codes on some IdPs).
            error_code = "unknown"
            try:
                error_code = resp.json().get("error", "unknown")
            except Exception:
                pass
            logger.warning(f"MCP OAuth token — Cognito error: {error_code}")
        return Response(
            status_code=resp.status_code,
            content=resp.content,
            headers={"Content-Type": resp.headers.get("content-type", "application/json")},
        )

    logger.info("MCP OAuth proxy endpoints enabled")
