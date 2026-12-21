"""Git access: the hardened subprocess environment, credential resolution and repository visibility."""

from __future__ import annotations

import os
from urllib.parse import unquote, urlparse

from ..core.logging_utils import ConfigurationError, get_logger
from ..gitcreds.providers import ProviderError, VisibilityError, get_visibility
from ..gitcreds.resolver import resolve_repo_credential
from .errors import ServiceError
from .git_url_policy import git_url_credentials_allowed

logger = get_logger(__name__)

# Hardened environment passed to every Git subprocess.
_GIT_SUBPROCESS_ENV: dict[str, str] = {
    **os.environ,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ASKPASS": "",
    "GIT_ALLOW_PROTOCOL": "https:ssh",
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "http.followRedirects",
    "GIT_CONFIG_VALUE_0": "false",
}


def resolve_git_auth(git_url: str, actor_sub: str | None) -> tuple[str | None, str | None]:
    """Resolve ``(host, http.extraHeader value)`` for cloning ``git_url`` as ``actor_sub``.

    Returns ``(host, None)`` when there is no usable credential — the caller then
    clones credential-free, exactly as before. Never raises: a missing/expired
    credential or a KMS error degrades to no-auth, and a private clone then fails
    loud downstream with the normal access error.
    """
    host = urlparse(git_url).hostname if git_url else None
    if not host or not actor_sub:
        return host, None
    try:
        provider, token = resolve_repo_credential(actor_sub, git_url)
        if provider is None or not token:
            return host, None
        return host, provider.git_auth_header(token)
    except Exception as e:  # never let auth resolution break the clone path
        logger.warning(f"Git auth resolution failed for host '{host}': {e}")
        return host, None


def _embedded_url_token(git_url: str) -> str | None:
    """Token from a clone URL's userinfo for the visibility probe: the password
    of ``user:token@host``, or a lone ``token@host``. ``None`` if absent;
    percent-decoded."""
    try:
        parsed = urlparse((git_url or "").strip())
    except Exception:
        return None
    raw = parsed.password or parsed.username
    return unquote(raw) if raw else None


def lookup_repo_visibility(git_url: str, actor_sub: str | None) -> str:
    """``"public"`` or ``"private"`` for ``git_url``.

    Uses the caller's saved token when there is one so private repos answer
    "private" rather than an anonymous 404. Fails closed: when visibility can't
    be determined the create fails rather than storing a guess — a rejected token
    is a 400, a provider non-answer (unreachable, 5xx, rate limit) is a 503.
    """
    token: str | None = None
    try:
        _, token = resolve_repo_credential(actor_sub, git_url)
    except Exception as e:
        logger.warning(f"Saved-token lookup failed; checking repo visibility without it: {e}")
        token = None
    # No saved token (e.g. no credentials KMS key): fall back to one embedded in
    # the clone URL, allowed only when CODEKB_ALLOW_CREDENTIALS_IN_GIT_URL is on.
    if not token and git_url_credentials_allowed():
        token = _embedded_url_token(git_url)
    try:
        return get_visibility(git_url, token)
    except VisibilityError as e:
        # The caller's saved token was rejected — actionable, so surface it.
        raise ServiceError(str(e), status_code=400) from e
    except ProviderError as e:
        # Provider gave no usable answer; fail rather than store a guessed value.
        raise ServiceError(str(e), status_code=503) from e
    except ConfigurationError as e:
        # A malformed custom-host config (normally rejected at startup) — surface
        # it as a service error rather than letting it escape as a 500.
        raise ServiceError(f"Git provider is misconfigured: {e}", status_code=503) from e


def _git_env(auth_host: str | None = None, auth_header: str | None = None) -> dict[str, str]:
    """Git subprocess env, optionally injecting a host-scoped auth header.

    The base env (``_GIT_SUBPROCESS_ENV``) is credential-free and hardened. When
    a token is available for the repo's host, add a SECOND git config pair binding
    an ``http.extraHeader`` to that exact host: the credential is sent only to
    that host, is never written to ``.git/config``, and never appears in argv.
    """
    if not (auth_host and auth_header):
        # No credential to inject — reuse the hardened singleton unchanged.
        return _GIT_SUBPROCESS_ENV
    env = dict(_GIT_SUBPROCESS_ENV)
    env["GIT_CONFIG_COUNT"] = "2"
    env["GIT_CONFIG_KEY_1"] = f"http.https://{auth_host}/.extraheader"
    env["GIT_CONFIG_VALUE_1"] = auth_header
    return env


def build_git_env(git_url: str, actor_sub: str | None) -> dict[str, str]:
    """Convenience: resolve the caller's token for ``git_url`` and build the env."""
    host, header = resolve_git_auth(git_url, actor_sub)
    return _git_env(host, header)
