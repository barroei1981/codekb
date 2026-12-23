"""HTTP helpers and errors shared by the Git-provider adapters."""

from __future__ import annotations

import base64
from typing import Any

import httpx

from ..core.config import get_config

# Max pages fetched per authz check. Pages are fetched one by one, so this caps the
# API calls per check: 50 pages × 100 = 5000 repos — more than anyone really has, so
# the full list is fetched in practice.
_MAX_PROVIDER_REPO_PAGES = 50


class ProviderError(Exception):
    """A provider-side failure (network, unexpected status, unsupported provider)."""


class TokenInvalid(ProviderError):
    """The supplied token was rejected by the provider (401/403)."""


def _http_timeout() -> float:
    """Seconds per provider call, read per call so later config applies."""
    return float(get_config("gitcreds.http_timeout", 10.0))


def _basic_auth_header(username: str, token: str) -> str:
    """Build an HTTP Basic ``Authorization`` header value.

    Git-over-HTTPS auth for every supported provider is Basic with a
    provider-specific pseudo-user and the token as the password.
    """
    raw = f"{username}:{token}".encode()
    return "Authorization: Basic " + base64.b64encode(raw).decode()


def _identity(body: Any, provider: str, *fields: str) -> str:
    """Read the username from ``body``, trying each name in ``fields`` in order.

    Raises ``ProviderError`` if none are found, listing only the keys (not values,
    which are user data).
    """
    if not isinstance(body, dict):
        raise ProviderError(
            f"{provider} returned {type(body).__name__} where an object was expected"
        )
    for field in fields:
        value = body.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    wanted = " or ".join(repr(f) for f in fields)
    raise ProviderError(f"{provider} response carries no {wanted}; keys received: {sorted(body)}")


def _list_get(url: str, headers: dict, params: dict, label: str) -> httpx.Response:
    """One GET on the permission-listing path. 401 and a non-rate-limit 403 are
    TokenInvalid (reconnect); a rate-limit 403, 429, 5xx or network error is a
    transient ProviderError."""
    try:
        r = httpx.get(url, headers=headers, params=params, timeout=_http_timeout())
    except httpx.HTTPError as e:
        raise ProviderError(f"Could not reach {label}: {e}") from e
    if r.status_code == 401:
        raise TokenInvalid("Invalid or expired token")
    if r.status_code == 429:
        raise ProviderError(f"{label} rate limit exceeded; please retry later")
    if r.status_code == 403:
        # GitHub returns 403 for primary rate limits (ratelimit headers set) — that's
        # transient. Any other 403 is a permanent rejection (SSO/SAML not authorized,
        # token missing a scope), so surface it as a reconnect, not a stuck 503.
        if r.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in r.headers:
            raise ProviderError(f"{label} rate limit exceeded; please retry later")
        raise TokenInvalid(f"{label} rejected the token (HTTP 403)")
    if r.status_code >= 400:
        raise ProviderError(f"{label} returned {r.status_code}")
    return r
