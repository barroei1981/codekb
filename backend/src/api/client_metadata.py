"""Client ID Metadata Documents: fetch, validate and cache the document an https client_id names."""

import asyncio
import json
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..core.config import get_config, get_positive_int
from ..service.outbound_address_policy import OutboundAddressError, resolve_public_addresses

logger = logging.getLogger("codekb.api")

# The CDK task security group allows outbound TCP 443 only.
_HTTPS_PORT = 443
_CACHE_MAX_ENTRIES = 256

REASON_NOT_FETCHED = "client metadata could not be fetched"
REASON_HOST_NOT_ALLOWED = "client metadata host is not allowed"
REASON_NOT_JSON = "client metadata is not valid JSON"
REASON_CLIENT_ID_MISMATCH = "client metadata client_id does not match"
REASON_REDIRECT_NOT_LISTED = "redirect_uri is not registered in client metadata"
REASON_UNSUPPORTED_AUTH = "client metadata requires an unsupported authentication method"
REASON_NOT_ACCEPTED = "client metadata documents are not accepted"
REASON_NOT_HTTPS = "client_id must be an https URL or a registered client id"


class ClientMetadataError(Exception):
    """A client_id could not be accepted; ``reason`` is safe to return to the caller."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ClientMetadata:
    client_id: str
    redirect_uris: tuple[str, ...]
    client_name: str | None


@dataclass(frozen=True)
class CimdSettings:
    enabled: bool
    timeout_seconds: int
    max_bytes: int
    cache_seconds: int

    @classmethod
    def from_config(cls) -> "CimdSettings":
        return cls(
            enabled=bool(get_config("oauth.cimd.enabled")),
            timeout_seconds=get_positive_int("oauth.cimd.timeout_seconds"),
            max_bytes=get_positive_int("oauth.cimd.max_bytes"),
            cache_seconds=get_positive_int("oauth.cimd.cache_seconds"),
        )


class ClientMetadataCache:
    """Validated documents by URL, for ``ttl_seconds``, at most 256 at once (oldest evicted)."""

    def __init__(self, ttl_seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._entries: OrderedDict[str, tuple[ClientMetadata, float]] = OrderedDict()

    def get(self, url: str) -> ClientMetadata | None:
        entry = self._entries.get(url)
        if entry is None:
            return None
        metadata, stored_at = entry
        if self._clock() - stored_at >= self._ttl_seconds:
            del self._entries[url]
            return None
        return metadata

    def put(self, url: str, metadata: ClientMetadata) -> None:
        self._entries[url] = (metadata, self._clock())
        self._entries.move_to_end(url)
        while len(self._entries) > _CACHE_MAX_ENTRIES:
            self._entries.popitem(last=False)


def names_a_url(client_id: str) -> bool:
    """Whether ``client_id`` looks like a URL (any scheme), as opposed to a registered id."""
    return "://" in client_id


def _split_client_id_url(client_id_url: str) -> tuple[str, str]:
    """The host and the path-and-query to request; refuse anything but a plain https URL."""
    parts = urlsplit(client_id_url)
    try:
        port = parts.port
    except ValueError:
        raise ClientMetadataError(REASON_HOST_NOT_ALLOWED) from None
    if parts.scheme != "https" or not parts.hostname or parts.fragment:
        raise ClientMetadataError(REASON_NOT_FETCHED)
    if parts.username is not None or parts.password is not None:
        raise ClientMetadataError(REASON_HOST_NOT_ALLOWED)
    if port not in (None, _HTTPS_PORT):
        raise ClientMetadataError(REASON_HOST_NOT_ALLOWED)
    target = parts.path or "/"
    return parts.hostname, f"{target}?{parts.query}" if parts.query else target


def _is_json_media_type(content_type: str) -> bool:
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/json" or media_type.endswith("+json")


async def _download(
    address: IPv4Address | IPv6Address,
    host: str,
    target: str,
    *,
    timeout_seconds: float,
    max_bytes: int,
) -> bytes:
    """GET ``target`` from ``address``, the one already checked, presenting ``host`` for TLS."""
    address_text = f"[{address}]" if address.version == 6 else str(address)
    body = bytearray()
    try:
        async with asyncio.timeout(timeout_seconds):
            async with httpx.AsyncClient(
                follow_redirects=False, timeout=timeout_seconds, verify=True
            ) as client:
                async with client.stream(
                    "GET",
                    f"https://{address_text}:{_HTTPS_PORT}{target}",
                    headers={"Host": host, "Accept": "application/json"},
                    extensions={"sni_hostname": host},
                ) as response:
                    if response.status_code != 200:
                        raise ClientMetadataError(REASON_NOT_FETCHED)
                    if not _is_json_media_type(response.headers.get("content-type", "")):
                        raise ClientMetadataError(REASON_NOT_JSON)
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            raise ClientMetadataError(REASON_NOT_FETCHED)
    except (httpx.HTTPError, TimeoutError):
        raise ClientMetadataError(REASON_NOT_FETCHED) from None
    return bytes(body)


def validate_client_metadata(document: dict[str, Any], client_id_url: str) -> ClientMetadata:
    """Accept a document that names ``client_id_url`` and describes a public authorization-code client."""
    if document.get("client_id") != client_id_url:
        raise ClientMetadataError(REASON_CLIENT_ID_MISMATCH)
    redirect_uris = document.get("redirect_uris")
    if (
        not isinstance(redirect_uris, list)
        or not redirect_uris
        or not all(isinstance(uri, str) for uri in redirect_uris)
    ):
        raise ClientMetadataError(REASON_NOT_JSON)
    if document.get("token_endpoint_auth_method", "none") != "none":
        raise ClientMetadataError(REASON_UNSUPPORTED_AUTH)
    grant_types = document.get("grant_types", ["authorization_code"])
    if not isinstance(grant_types, list) or "authorization_code" not in grant_types:
        raise ClientMetadataError(REASON_UNSUPPORTED_AUTH)
    client_name = document.get("client_name")
    return ClientMetadata(
        client_id=client_id_url,
        redirect_uris=tuple(redirect_uris),
        client_name=client_name if isinstance(client_name, str) else None,
    )


async def fetch_client_metadata(
    client_id_url: str, *, timeout_seconds: float, max_bytes: int
) -> ClientMetadata:
    """Fetch and validate the document at ``client_id_url``; one attempt, no redirects."""
    host, target = _split_client_id_url(client_id_url)
    try:
        addresses = await asyncio.to_thread(resolve_public_addresses, host)
    except OutboundAddressError as refused:
        raise ClientMetadataError(
            REASON_NOT_FETCHED if refused.category == "unresolved" else REASON_HOST_NOT_ALLOWED
        ) from None
    # Connect to the address that was checked, so a second DNS answer cannot redirect the request.
    body = await _download(
        addresses[0], host, target, timeout_seconds=timeout_seconds, max_bytes=max_bytes
    )
    try:
        document = json.loads(body)
    except ValueError:
        raise ClientMetadataError(REASON_NOT_JSON) from None
    if not isinstance(document, dict):
        raise ClientMetadataError(REASON_NOT_JSON)
    return validate_client_metadata(document, client_id_url)


async def load_client_metadata(
    client_id_url: str, redirect_uri: str, cache: ClientMetadataCache, settings: CimdSettings
) -> ClientMetadata:
    """The validated document for ``client_id_url``, which must list ``redirect_uri``."""
    host = urlsplit(client_id_url).hostname
    metadata = cache.get(client_id_url)
    cached = metadata is not None
    try:
        if metadata is None:
            metadata = await fetch_client_metadata(
                client_id_url,
                timeout_seconds=settings.timeout_seconds,
                max_bytes=settings.max_bytes,
            )
            cache.put(client_id_url, metadata)
        if redirect_uri not in metadata.redirect_uris:
            raise ClientMetadataError(REASON_REDIRECT_NOT_LISTED)
    except ClientMetadataError as refused:
        logger.warning("oauth_cimd.refused host=%s reason=%s", host, refused.reason)
        raise
    logger.info("oauth_cimd.accepted host=%s cached=%s", host, cached)
    return metadata
