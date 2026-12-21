"""Settings that api/app.py and api/auth.py used to read from os.environ.

Each one is now read through get_config. For every variable these tests prove
that a set value takes effect and that an unset one keeps the previous default.
"""

import importlib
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
    "CODEKB_S3_REGION",
    "CODEKB_REQUIRE_AUTHENTICATION",
    "CODEKB_REQUIRE_AUTH",
    "CODEKB_COGNITO_USER_POOL_ID",
    "CODEKB_COGNITO_REGION",
    "CODEKB_COGNITO_DOMAIN_URL",
    "CODEKB_COGNITO_MCP_CLIENT_ID",
    "CODEKB_COGNITO_APP_CLIENT_IDS",
    "CODEKB_COGNITO_IDP_NAME",
    "CODEKB_PUBLIC_DOMAIN",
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


@contextmanager
def auth_module(**overrides: str):
    """Reload api.auth under the given environment, then restore it."""
    import src.api.auth as auth

    with environment(**overrides):
        yield importlib.reload(auth)
    importlib.reload(auth)


SETTINGS = [
    # (env var, config key, value to set, default when unset)
    ("CODEKB_TRUSTED_HOSTS", "security.trusted_hosts", "a.test b.test", ""),
    ("CODEKB_ROOT_PATH", "server.root_path", "/codekb", ""),
    ("CODEKB_BIND_HOST", "server.bind_host", "0.0.0.0", "127.0.0.1"),
    ("CODEKB_BIND_PORT", "server.bind_port", "9001", 8000),
    ("CODEKB_COGNITO_APP_CLIENT_IDS", "authn.cognito.app_client_ids", "x,y", ""),
    ("CODEKB_PUBLIC_DOMAIN", "authn.public_domain", "kb.example.test", None),
    ("CODEKB_COGNITO_IDP_NAME", "authn.cognito.idp_name", "corp", None),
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


def test_auth_reads_cognito_settings():
    with auth_module(
        CODEKB_COGNITO_USER_POOL_ID="us-east-1_Pool",
        CODEKB_COGNITO_DOMAIN_URL="https://auth.example.test",
        CODEKB_COGNITO_MCP_CLIENT_ID="mcp-client",
        CODEKB_COGNITO_APP_CLIENT_IDS=" a , ,b ",
        CODEKB_PUBLIC_DOMAIN="kb.example.test",
        CODEKB_COGNITO_IDP_NAME="corp",
    ) as auth:
        assert auth._COGNITO_USER_POOL_ID == "us-east-1_Pool"
        assert auth._COGNITO_DOMAIN_URL == "https://auth.example.test"
        assert auth._COGNITO_MCP_CLIENT_ID == "mcp-client"
        assert auth._COGNITO_APP_CLIENT_IDS == ["a", "b"]
        assert auth._PUBLIC_DOMAIN == "kb.example.test"
        assert auth._COGNITO_IDP_NAME == "corp"


def test_auth_unset_settings_keep_previous_defaults():
    with auth_module() as auth:
        assert auth._COGNITO_USER_POOL_ID is None
        assert auth._COGNITO_DOMAIN_URL is None
        assert auth._COGNITO_MCP_CLIENT_ID is None
        assert auth._COGNITO_APP_CLIENT_IDS == []
        assert auth._PUBLIC_DOMAIN is None
        assert auth._COGNITO_IDP_NAME is None


def test_cognito_region_is_used_when_set():
    with auth_module(CODEKB_COGNITO_REGION="eu-west-1", CODEKB_S3_REGION="ap-south-1") as auth:
        assert auth._COGNITO_REGION == "eu-west-1"


def test_cognito_region_falls_back_to_s3_region():
    with auth_module(CODEKB_S3_REGION="ap-south-1") as auth:
        assert auth._COGNITO_REGION == "ap-south-1"


def test_cognito_region_falls_back_to_us_east_1():
    with auth_module() as auth:
        assert auth._COGNITO_REGION == "us-east-1"


def test_cognito_region_empty_stays_empty():
    with auth_module(CODEKB_COGNITO_REGION="", CODEKB_S3_REGION="ap-south-1") as auth:
        assert auth._COGNITO_REGION == ""


def test_idp_name_empty_is_unset():
    with auth_module(CODEKB_COGNITO_IDP_NAME="") as auth:
        assert auth._COGNITO_IDP_NAME is None
