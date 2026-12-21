"""CODEKB_ALLOWED_GIT_HOSTS is read through get_config (key git.allowed_hosts)."""

from unittest.mock import patch

import pytest

from src.core.config import get_config
from src.service.git_url_policy import _allowed_git_hosts, allowed_git_hosts
from test.config_reload_support import set_env_and_reload_config

_VARIABLE = "CODEKB_ALLOWED_GIT_HOSTS"


def _set(monkeypatch, value):
    set_env_and_reload_config(monkeypatch, _VARIABLE, value)


def test_variable_maps_to_git_allowed_hosts(monkeypatch):
    _set(monkeypatch, "github.com")
    assert get_config("git.allowed_hosts") == "github.com"


def test_unset_keeps_the_empty_default(monkeypatch):
    _set(monkeypatch, None)
    assert get_config("git.allowed_hosts") == ""
    assert _allowed_git_hosts() == frozenset()


def test_set_takes_effect_after_reload(monkeypatch):
    _set(monkeypatch, "Git.Example.org, github.com  gitlab.com")
    assert _allowed_git_hosts() == frozenset({"git.example.org", "github.com", "gitlab.com"})
    assert allowed_git_hosts() == ["git.example.org", "github.com", "gitlab.com"]


@pytest.mark.parametrize("value", ["", "   ", " , ,\t"])
def test_empty_or_blank_value_allows_no_host(monkeypatch, value):
    _set(monkeypatch, value)
    assert _allowed_git_hosts() == frozenset()


def test_allowlist_is_read_through_get_config():
    with patch("src.service.git_url_policy.get_config", return_value="Example.com") as reader:
        assert _allowed_git_hosts() == frozenset({"example.com"})
    reader.assert_called_once_with("git.allowed_hosts", "")
