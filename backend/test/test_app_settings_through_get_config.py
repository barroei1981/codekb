"""Settings that api/app.py used to read from os.environ.

Each one is now read through get_config. For every variable these tests prove
that a set value takes effect and that an unset one keeps the previous default.
"""

import os
from contextlib import contextmanager
from unittest.mock import patch

import pytest

import src.core.config as config_module

_SETTING_ENV_VARS = (
    "CODEKB_TRUSTED_HOSTS",
    "CODEKB_ROOT_PATH",
    "CODEKB_BIND_HOST",
    "CODEKB_BIND_PORT",
)


def _reload_config() -> None:
    config_module._config_manager = None
    config_module.get_config_manager().load_configuration()


@contextmanager
def environment(**overrides: str):
    """Apply env overrides on a clean slate and rebuild the config from them."""
    with patch.dict(os.environ, overrides, clear=False):
        for name in _SETTING_ENV_VARS:
            if name not in overrides:
                os.environ.pop(name, None)
        _reload_config()
        yield
    _reload_config()


SETTINGS = [
    # (env var, config key, value to set, default when unset)
    ("CODEKB_TRUSTED_HOSTS", "security.trusted_hosts", "a.test b.test", ""),
    ("CODEKB_ROOT_PATH", "server.root_path", "/codekb", ""),
    ("CODEKB_BIND_HOST", "server.bind_host", "0.0.0.0", "127.0.0.1"),
    ("CODEKB_BIND_PORT", "server.bind_port", "9001", 8000),
]


@pytest.mark.parametrize("env_var, key, value, default", SETTINGS)
def test_set_variable_takes_effect(env_var, key, value, default):
    with environment(**{env_var: value}):
        assert config_module.get_config(key) == value


@pytest.mark.parametrize("env_var, key, value, default", SETTINGS)
def test_unset_variable_keeps_previous_default(env_var, key, value, default):
    with environment():
        assert config_module.get_config(key) == default


def test_trusted_hosts_extend_the_loopback_hosts():
    import src.api.app as app

    with environment(CODEKB_TRUSTED_HOSTS="kb.example.test, other.test"):
        hosts = app._trusted_request_hosts()
    assert {"kb.example.test", "other.test"} <= hosts
    assert app._LOOPBACK_HOSTS <= hosts


def test_trusted_hosts_unset_is_only_loopback():
    import src.api.app as app

    with environment():
        assert app._trusted_request_hosts() == frozenset(app._LOOPBACK_HOSTS)


def test_main_binds_configured_host_and_port():
    import src.api.app as app

    with environment(CODEKB_BIND_HOST="0.0.0.0", CODEKB_BIND_PORT="9001"):
        with patch("uvicorn.run") as run:
            app.main()
    assert run.call_args.kwargs["host"] == "0.0.0.0"
    assert run.call_args.kwargs["port"] == 9001


def test_main_binds_loopback_8000_by_default():
    import src.api.app as app

    with environment():
        with patch("uvicorn.run") as run:
            app.main()
    assert run.call_args.kwargs["host"] == "127.0.0.1"
    assert run.call_args.kwargs["port"] == 8000


def test_invalid_bind_port_raises_as_before():
    import src.api.app as app

    with environment(CODEKB_BIND_PORT="not-a-port"):
        with patch("uvicorn.run"):
            with pytest.raises(ValueError):
                app.main()
