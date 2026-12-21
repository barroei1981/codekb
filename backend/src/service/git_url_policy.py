"""Git URL validation, feature flags and the Git host allowlist."""

from __future__ import annotations

import os
from urllib.parse import urlparse

from ..core.config import require_config
from .errors import ServiceError
from .outbound_address_policy import _assert_git_host_resolves_safely

# URL transports accepted for standard Git remotes.
ALLOWED_GIT_URL_SCHEMES = frozenset({"https", "ssh"})

# Env var holding the REQUIRED comma/whitespace-separated Git host allowlist.
_ALLOWED_GIT_HOSTS_ENV = "CODEKB_ALLOWED_GIT_HOSTS"


def _allowed_git_hosts() -> frozenset[str]:
    """Parse the required host allowlist from the environment.

    Empty when unset. validate_git_url treats an empty allowlist as fail-closed
    (reject every host), not as "no restriction". Hosts are lowercased; commas
    and whitespace both act as separators.
    """
    raw = os.environ.get(_ALLOWED_GIT_HOSTS_ENV, "")
    tokens = raw.replace(",", " ").split()
    return frozenset(t.strip().lower() for t in tokens if t.strip())


def allowed_git_hosts() -> list[str]:
    """Public accessor: the effective Git host allowlist as a sorted list.

    Empty when fail-closed (no host permitted, so repository-by-URL analysis is
    disabled). Mirrors exactly what validate_git_url enforces, so callers such as
    the read-only Settings view show the same allowlist the validator applies.
    """
    return sorted(_allowed_git_hosts())


def zip_upload_enabled() -> bool:
    """Whether the zip-upload source is enabled for this deployment."""
    return bool(require_config("features.zip_upload_enabled"))


def git_url_credentials_allowed() -> bool:
    """Whether a git URL may embed credentials (https://user:token@host/...)."""
    return bool(require_config("features.allow_credentials_in_git_url"))


def overview_generation_enabled() -> bool:
    """Whether on-demand overview generation (Space + Hyperspace) is enabled."""
    return bool(require_config("features.overview_generation_enabled"))


def business_relevance_enabled() -> bool:
    """Whether spaces may score business relevance and skip low-relevance functions."""
    return bool(require_config("features.business_relevance_enabled"))


def agent_hopper_enabled() -> bool:
    """Whether the Agent Hopper chat (chat and impact analysis) is enabled."""
    return bool(require_config("features.agent_hopper_enabled"))


def git_private_addresses_allowed() -> bool:
    """Whether a Git host may resolve to a private or loopback address.

    Off by default. The post-resolution SSRF guard (see
    ``_assert_git_host_resolves_safely``) rejects any host that resolves onto a
    private (RFC1918 / unique-local) or loopback address. A deployment whose only
    Git server is self-hosted on a private network AND reached by hostname sets
    ``CODEKB_ALLOW_PRIVATE_GIT_ADDRESSES=true`` to permit it. Link-local /
    metadata, multicast, reserved and unspecified addresses are ALWAYS rejected,
    even with this flag on.
    """
    return bool(require_config("features.allow_private_git_addresses"))


def _host_in_allowlist(hostname: str, allowlist: frozenset[str]) -> bool:
    """True if hostname equals, or is a dotted subdomain of, an allowlisted host."""
    host = hostname.lower()
    return any(host == allowed or host.endswith("." + allowed) for allowed in allowlist)


def validate_git_url(git_url: str) -> str:
    """Validate a git URL against the SSRF controls, returning the trimmed URL.

    Layered controls, in order:
    1. Scheme allowlist (https/ssh) — blocks ext:: RCE, file:// reads, plaintext.
    2. Host allowlist (CODEKB_ALLOWED_GIT_HOSTS) — FAIL-CLOSED and REQUIRED. With
       no allowlist configured, every host is rejected. Otherwise the host must
       match an entry exactly or be a dotted subdomain.
    3. Post-resolution address guard — the host is resolved and the URL is
       rejected if it lands on a private, loopback or link-local/metadata
       address. The name-only allowlist cannot see this: an allowlisted name (or
       a subdomain of one) can still point at an internal address via DNS. See
       _assert_git_host_resolves_safely and CODEKB_ALLOW_PRIVATE_GIT_ADDRESSES.
    4. Embedded credentials (userinfo) — rejected unless
       CODEKB_ALLOW_CREDENTIALS_IN_GIT_URL is enabled.

    Raises ServiceError on any violation.
    """
    candidate = (git_url or "").strip()
    if not candidate:
        raise ServiceError("git_url is required.")

    try:
        parts = urlparse(candidate)
        hostname = (parts.hostname or "").strip("[]")
    except ValueError:
        raise ServiceError("git_url has an invalid host.")
    scheme = parts.scheme.lower()

    if not scheme:
        raise ServiceError("git_url must start with https:// or ssh://. ")

    if scheme not in ALLOWED_GIT_URL_SCHEMES:
        raise ServiceError(
            f"git_url scheme '{scheme}' is not supported. "
            f"Use {' or '.join(sorted(ALLOWED_GIT_URL_SCHEMES))}."
        )

    if not parts.netloc:
        raise ServiceError("git_url must include a host.")

    # urlparse ends the authority at the first "/", "?" or "#"; git's ssh parser
    # ends it only at the first "/". Require both views to agree, or
    # "ssh://git@github.com?@evil/..." passes as github.com while ssh connects
    # to evil.
    _, separator, after_scheme = candidate.partition("://")
    if not separator or after_scheme.split("/", 1)[0] != parts.netloc:
        raise ServiceError("git_url has an invalid host.")

    # Git percent-decodes the user name and host before connecting; urlparse
    # does not, so an encoded "@" or "/" would let the two disagree on the host.
    if "%" in parts.netloc:
        raise ServiceError(
            "git_url must not contain percent-encoded characters in the user name or host."
        )

    if not hostname:
        raise ServiceError("git_url must include a host.")

    # Host allowlist — FAIL-CLOSED. An explicit allowlist is required; with none
    # configured no host is permitted. This is the authoritative SSRF control.
    allowlist = _allowed_git_hosts()
    if not allowlist:
        raise ServiceError(
            "No Git hosts are permitted on this instance. Set "
            f"{_ALLOWED_GIT_HOSTS_ENV} to the Git host(s) you allow "
            "(comma or space separated), e.g. 'github.com'."
        )
    if not _host_in_allowlist(hostname, allowlist):
        raise ServiceError(
            f"git_url host '{hostname}' is not in the allowed Git hosts list "
            f"({_ALLOWED_GIT_HOSTS_ENV})."
        )

    # Post-resolution SSRF guard. The allowlist matched a name; make sure that
    # name does not resolve onto an internal, loopback or metadata address.
    _assert_git_host_resolves_safely(hostname, allowlist)

    # A password is always a secret, whatever the scheme. A bare username is only
    # a secret over http(s); the "git" in ssh://git@host is a user name, not one.
    if (
        parts.password or (scheme in ("http", "https") and parts.username)
    ) and not git_url_credentials_allowed():
        raise ServiceError(
            "Remove the username or token from the git_url. Enter the plain clone "
            "URL and save a git credential on the Git credentials page instead. "
            "(An administrator can allow URL-embedded credentials by setting "
            "CODEKB_ALLOW_CREDENTIALS_IN_GIT_URL=true.)"
        )

    return candidate


def validate_git_host(host: str) -> str:
    """Validate a bare Git host against the same fail-closed allowlist as
    validate_git_url, returning it lowercased.

    For the connection paths that take a self-hosted host directly (not a full
    URL): blocks pointing token validation at internal/metadata addresses, via
    both the name allowlist and the same post-resolution address guard as
    validate_git_url.
    Raises ServiceError on any violation.
    """
    hostname = (host or "").strip().strip("[]").lower()
    if not hostname:
        raise ServiceError("A host is required.")
    allowlist = _allowed_git_hosts()
    if not allowlist:
        raise ServiceError(
            "No Git hosts are permitted on this instance. Set "
            f"{_ALLOWED_GIT_HOSTS_ENV} to the Git host(s) you allow "
            "(comma or space separated), e.g. 'github.com'."
        )
    if not _host_in_allowlist(hostname, allowlist):
        raise ServiceError(
            f"Host '{hostname}' is not in the allowed Git hosts list ({_ALLOWED_GIT_HOSTS_ENV})."
        )
    _assert_git_host_resolves_safely(hostname, allowlist)
    return hostname
