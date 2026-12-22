"""The suite must never touch the machine-wide /tmp/codekb source cache.

conftest redirects ``SOURCE_CACHE_ROOT`` to a per-test directory so that two test
processes cannot corrupt each other's cache. These tests fail if a binding of the
constant is left pointing at the real location.
"""

from pathlib import Path
from unittest.mock import MagicMock

from src.service import codekb_service, source_provider
from src.service.source_provider import SourceCodeProvider

REAL_CACHE_ROOT = Path("/tmp/codekb")


def test_every_binding_of_the_cache_root_is_redirected():
    assert source_provider.SOURCE_CACHE_ROOT != REAL_CACHE_ROOT
    assert codekb_service.SOURCE_CACHE_ROOT == source_provider.SOURCE_CACHE_ROOT


def test_a_default_provider_uses_the_redirected_root():
    provider = SourceCodeProvider(MagicMock())

    assert provider.cache_root == source_provider.SOURCE_CACHE_ROOT
