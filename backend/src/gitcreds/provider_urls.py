"""Reading hosts and origins out of the URLs the Git providers are given."""

from __future__ import annotations

from typing import NamedTuple, Optional
from urllib.parse import urljoin, urlparse

from ..core.logging_utils import ConfigurationError


class _SelfHosted(NamedTuple):
    """A self-hosted instance: ``host`` matches repo URLs, ``base_url`` reaches its API."""

    host: str
    base_url: str


def _parse_self_hosted(raw: Optional[str], env_var: str) -> Optional[_SelfHosted]:
    """Parse a self-hosted URL (``None`` if unset); bad scheme/host/port raises ``ConfigurationError``."""
    raw = (raw or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ConfigurationError(
            f"{env_var} must be a full URL starting with http:// or https:// "
            f"(e.g. https://github.example.com or https://github.example.com:8443); got {raw!r}."
        )
    try:
        port = parsed.port
    except ValueError as e:
        raise ConfigurationError(
            f"{env_var} has an invalid port in {raw!r}: {e}. A port must be between 1 and 65535."
        ) from e
    host = (parsed.hostname or "").lower()
    if not host:
        raise ConfigurationError(
            f"{env_var} is missing a host in {raw!r}. "
            f"Use http(s)://host[:port], e.g. https://github.example.com:8443."
        )
    base_url = f"{scheme}://{host}" + (f":{port}" if port is not None else "")
    return _SelfHosted(host=host, base_url=base_url)


def _bare_host(value: Optional[str]) -> str:
    """Hostname from a bare host or a full URL, lowercased (``""`` if empty)."""
    v = (value or "").strip().lower()
    if not v:
        return ""
    return urlparse(v if "://" in v else "//" + v).hostname or v


def _same_origin(base: str, target: str) -> bool:
    """True if ``target`` (possibly relative to ``base``) is the same scheme, host
    and port as ``base`` — used to follow a redirect without ever sending the
    token to a different origin."""
    a, b = urlparse(base), urlparse(urljoin(base, target))
    return (a.scheme, a.hostname, a.port) == (b.scheme, b.hostname, b.port)
