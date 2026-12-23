"""resolve_public_addresses: the strict policy for destinations a caller names (never an allow-list)."""

import ipaddress

import pytest

from test.config_reload_support import set_env_and_reload_config
from src.service.errors import ServiceError
from src.service.outbound_address_policy import OutboundAddressError, resolve_public_addresses

PUBLIC_ADDRESS = ipaddress.ip_address("93.184.216.34")


def _resolves_to(monkeypatch, *addresses: str) -> None:
    parsed = [ipaddress.ip_address(address) for address in addresses]
    monkeypatch.setattr(
        "src.service.outbound_address_policy._resolve_host_addresses", lambda hostname: parsed
    )


def test_public_name_returns_every_resolved_address(monkeypatch):
    _resolves_to(monkeypatch, "93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946")

    addresses = resolve_public_addresses("example.com")

    assert [str(address) for address in addresses] == [
        "93.184.216.34",
        "2606:2800:220:1:248:1893:25c8:1946",
    ]


@pytest.mark.parametrize(
    ("address", "category"),
    [
        ("10.0.0.5", "private"),
        ("192.168.1.1", "private"),
        ("127.0.0.1", "loopback"),
        ("::1", "loopback"),
        ("169.254.169.254", "link-local/metadata"),
        ("0.0.0.0", "unspecified"),
        ("224.0.0.1", "multicast"),
        ("::ffff:10.0.0.5", "private"),
    ],
)
def test_a_name_resolving_to_a_blocked_address_is_refused(monkeypatch, address, category):
    _resolves_to(monkeypatch, address)

    with pytest.raises(OutboundAddressError) as refused:
        resolve_public_addresses("example.com")

    assert refused.value.category == category


def test_one_blocked_address_among_public_ones_refuses_the_name(monkeypatch):
    _resolves_to(monkeypatch, "93.184.216.34", "10.0.0.5")

    with pytest.raises(OutboundAddressError) as refused:
        resolve_public_addresses("example.com")

    assert refused.value.category == "private"


def test_private_addresses_stay_refused_when_the_git_opt_in_is_set(monkeypatch):
    monkeypatch.setenv("CODEKB_ALLOW_PRIVATE_GIT_ADDRESSES", "true")
    set_env_and_reload_config(monkeypatch, "CODEKB_ALLOWED_GIT_HOSTS", "10.0.0.5 example.com")
    _resolves_to(monkeypatch, "10.0.0.5")

    with pytest.raises(OutboundAddressError):
        resolve_public_addresses("example.com")
    with pytest.raises(OutboundAddressError):
        resolve_public_addresses("10.0.0.5")


@pytest.mark.parametrize(
    ("literal", "category"),
    [("127.0.0.1", "loopback"), ("10.0.0.5", "private"), ("::1", "loopback")],
)
def test_ip_literals_are_classified_without_resolving(monkeypatch, literal, category):
    def fail_if_resolved(hostname):
        raise AssertionError("an IP literal must not be resolved")

    monkeypatch.setattr(
        "src.service.outbound_address_policy._resolve_host_addresses", fail_if_resolved
    )

    with pytest.raises(OutboundAddressError) as refused:
        resolve_public_addresses(literal)

    assert refused.value.category == category


def test_a_public_ip_literal_is_returned_as_is():
    assert resolve_public_addresses("93.184.216.34") == [PUBLIC_ADDRESS]


def test_a_name_that_does_not_resolve_is_refused(monkeypatch):
    def unresolvable(hostname):
        raise ServiceError("could not be resolved")

    monkeypatch.setattr("src.service.outbound_address_policy._resolve_host_addresses", unresolvable)

    with pytest.raises(OutboundAddressError) as refused:
        resolve_public_addresses("nowhere.invalid")

    assert refused.value.category == "unresolved"
