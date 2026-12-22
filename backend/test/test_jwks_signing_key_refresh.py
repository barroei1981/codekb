"""The shared JWKS lookup: cached keys, one forced refresh on an unknown key id, rate limit."""

from types import SimpleNamespace

import pytest

from src.api import auth


class FakeJwksClient:
    """A key set whose content changes when fetch_data() is called."""

    def __init__(self, known_after_fetch: bool, fetch_error: Exception | None = None):
        self.known = False
        self.known_after_fetch = known_after_fetch
        self.fetch_error = fetch_error
        self.fetch_count = 0

    def get_signing_key_from_jwt(self, token):
        if not self.known:
            raise LookupError("unknown kid")
        return SimpleNamespace(key="signing-key")

    def fetch_data(self):
        self.fetch_count += 1
        if self.fetch_error:
            raise self.fetch_error
        self.known = self.known_after_fetch


@pytest.fixture
def clock(monkeypatch):
    now = {"value": 1000.0}
    monkeypatch.setattr(auth, "time", SimpleNamespace(monotonic=lambda: now["value"]))
    monkeypatch.setattr(auth, "_last_jwks_refresh_time", 0.0)
    return now


def test_cached_key_is_returned_without_a_refresh(clock):
    client = FakeJwksClient(known_after_fetch=True)
    client.known = True

    assert auth._signing_key_with_refresh(client, "token").key == "signing-key"
    assert client.fetch_count == 0


def test_unknown_key_id_refreshes_once_and_resolves(clock):
    client = FakeJwksClient(known_after_fetch=True)

    assert auth._signing_key_with_refresh(client, "token").key == "signing-key"
    assert client.fetch_count == 1


def test_second_unknown_key_inside_the_interval_does_not_refetch(clock):
    client = FakeJwksClient(known_after_fetch=False)

    assert auth._signing_key_with_refresh(client, "token") is None
    clock["value"] += auth._JWKS_REFRESH_INTERVAL_SECONDS - 1
    assert auth._signing_key_with_refresh(client, "token") is None

    assert client.fetch_count == 1


def test_refresh_is_allowed_again_after_the_interval(clock):
    client = FakeJwksClient(known_after_fetch=False)

    auth._signing_key_with_refresh(client, "token")
    clock["value"] += auth._JWKS_REFRESH_INTERVAL_SECONDS
    auth._signing_key_with_refresh(client, "token")

    assert client.fetch_count == 2


def test_fetch_failure_resolves_to_none(clock):
    client = FakeJwksClient(known_after_fetch=True, fetch_error=OSError("unreachable"))

    assert auth._signing_key_with_refresh(client, "token") is None
