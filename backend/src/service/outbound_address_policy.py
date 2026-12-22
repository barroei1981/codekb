"""Outbound address policy: classify and resolve hosts so a clone cannot reach an internal address."""

from __future__ import annotations

import ipaddress
import socket

from .errors import ServiceError

# What ipaddress.ip_address() returns — the concrete union, so the IP-category
# properties (is_private, is_loopback, …) are visible to the type checker.
_IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# NAT64 Well-Known Prefix (RFC 6052 §2.1).
_NAT64_WELL_KNOWN_PREFIX = ipaddress.ip_network("64:ff9b::/96")


def _as_ip_address(host: str) -> _IpAddress | None:
    """Parse ``host`` as an IP literal, or return None if it is a name.

    The host has already had any ``[...]`` IPv6 brackets stripped by the caller.
    """
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _blocked_address_category(ip: _IpAddress, *, allow_private: bool) -> str | None:
    """Name the disallowed category ``ip`` falls into, or None if it is allowed.

    Always blocked (never a legitimate remote Git host, and the opt-in does NOT
    override these):
      - link-local — 169.254.0.0/16 and IPv6 fe80::/10; the cloud instance
        metadata endpoint 169.254.169.254 lives here, so this is the primary
        SSRF target,
      - multicast, reserved, and the unspecified address (0.0.0.0 / ::).

    Blocked unless ``allow_private`` is set:
      - loopback (127.0.0.0/8, ::1),
      - private — RFC1918 (10/8, 172.16/12, 192.168/16) and IPv6 unique-local.

    IPv6 wrappers around an IPv4 target (IPv4-mapped, 6to4, Teredo, and the
    NAT64 Well-Known Prefix 64:ff9b::/96) are unwrapped first so an internal v4
    address cannot be smuggled through them. NAT64 network-specific prefixes
    (RFC 6052 §2.2 / RFC 8215) carry no marker ``ipaddress`` can recognise and
    are not unwrapped.
    """
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    sixtofour = getattr(ip, "sixtofour", None)
    if sixtofour is not None:
        ip = sixtofour
    teredo = getattr(ip, "teredo", None)
    if teredo is not None:
        # teredo is (server, client); the client is the tunnelled destination.
        ip = teredo[1]
    if isinstance(ip, ipaddress.IPv6Address) and ip in _NAT64_WELL_KNOWN_PREFIX:
        # The embedded IPv4 target is the low 32 bits of the NAT64 address.
        ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)

    # Order matters: Python's ``ipaddress`` reports some addresses in several
    # categories at once (``::1`` is both loopback and reserved; ``240.0.0.0/4``
    # is both private and reserved). Classify the specific, intended meaning
    # first — loopback/unspecified before the catch-all reserved, and reserved
    # before the very broad ``is_private`` — so the opt-in gates exactly the
    # loopback and RFC1918/ULA ranges and nothing else.
    if ip.is_link_local:
        return "link-local/metadata"
    if ip.is_multicast:
        return "multicast"
    if ip.is_unspecified:
        return "unspecified"
    if ip.is_loopback:
        return None if allow_private else "loopback"
    if ip.is_reserved:
        return "reserved"
    if ip.is_private:
        return None if allow_private else "private"
    return None


def _resolve_host_addresses(hostname: str) -> list[_IpAddress]:
    """Resolve ``hostname`` to the full set of A/AAAA addresses git would use.

    Fail-closed: a name that cannot be resolved raises ServiceError rather than
    being waved through. Returns de-duplicated, zone-stripped addresses.
    """
    try:
        infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ServiceError(f"git_url host '{hostname}' could not be resolved ({exc}).")

    addresses: list[_IpAddress] = []
    seen: set[str] = set()
    for _family, _type, _proto, _canon, sockaddr in infos:
        raw = str(sockaddr[0]).split("%", 1)[0]  # drop any IPv6 %zone suffix
        if raw in seen:
            continue
        seen.add(raw)
        parsed = _as_ip_address(raw)
        if parsed is not None:
            addresses.append(parsed)

    if not addresses:
        raise ServiceError(f"git_url host '{hostname}' could not be resolved.")
    return addresses


class OutboundAddressError(Exception):
    """A destination was refused; category names why (a blocked range, or "unresolved")."""

    def __init__(self, category: str) -> None:
        super().__init__(category)
        self.category = category


def resolve_public_addresses(hostname: str) -> list[_IpAddress]:
    """Resolve hostname and return its addresses, all of which must be public.

    Unlike the Git guard no opt-in applies: private and loopback addresses are
    refused here as well as the always-blocked ranges. An IP literal is
    classified without resolving. Raises OutboundAddressError(category) when the
    name does not resolve or any address is blocked.
    """
    literal = _as_ip_address(hostname)
    if literal is not None:
        candidates = [literal]
    else:
        try:
            candidates = _resolve_host_addresses(hostname)
        except ServiceError:
            raise OutboundAddressError("unresolved") from None
    for ip in candidates:
        category = _blocked_address_category(ip, allow_private=False)
        if category is not None:
            raise OutboundAddressError(category)
    return candidates


def _assert_git_host_resolves_safely(hostname: str, allowlist: frozenset[str]) -> None:
    """Post-resolution SSRF guard: reject a host that lands on an internal address.

    The host allowlist matches on name only, so an allowlisted name — or a
    dotted subdomain of one, or any name whose DNS answer an attacker can
    influence — can still resolve to a private, loopback or cloud-metadata
    address. This resolves the host and rejects those before git is invoked.

    An IP literal that the operator placed on the allowlist by its exact value
    names one unambiguous target with no DNS indirection to rebind, so it is
    trusted for the private/loopback gate — that is how a self-hosted Git server
    on a private VPC address is allowed. It is NOT a skip of the always-blocked
    gates: link-local/metadata, multicast, reserved and unspecified addresses
    stay rejected even when the literal is on the allowlist, matching the
    documented guarantee. Every other host (including an IP literal reached only
    via a subdomain-style allowlist match) is resolved and classified.

    Raises ServiceError if any resolved address is in a disallowed range.
    """
    # git_url_policy imports this module at load time, so the import waits until first use.
    from .git_url_policy import git_private_addresses_allowed

    allow_private = git_private_addresses_allowed()

    literal = _as_ip_address(hostname)
    literal_on_allowlist = literal is not None and hostname.lower() in allowlist

    candidates = [literal] if literal is not None else _resolve_host_addresses(hostname)
    for ip in candidates:
        # An exact-match IP literal on the allowlist trusts the private/loopback
        # opt-in only; the always-blocked categories (link-local/metadata,
        # multicast, reserved, unspecified) still apply so a literal like
        # 169.254.169.254 can never be waved through.
        category = _blocked_address_category(
            ip, allow_private=allow_private or literal_on_allowlist
        )
        if category is None:
            continue
        hint = (
            " Set CODEKB_ALLOW_PRIVATE_GIT_ADDRESSES=true only if this host is a "
            "trusted Git server on your private network."
            if category in ("private", "loopback")
            else ""
        )
        raise ServiceError(
            f"git_url host '{hostname}' resolves to a disallowed {category} "
            f"address ({ip}); refusing to clone from it.{hint}"
        )
