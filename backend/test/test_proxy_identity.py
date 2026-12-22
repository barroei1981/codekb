"""authn.mode=proxy_jwt: identity only from a signed JWT in the proxy's header, fail closed.

Keys are generated here and the JWKS client is replaced by a fake that returns the test key,
so nothing touches the network. Mode and startup cases reload ``src.api.auth`` under a patched
environment, the way a fresh process start resolves its settings.
"""

import json
import logging
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

jwt = pytest.importorskip("jwt")

from cryptography.hazmat.primitives.asymmetric import ec, rsa  # noqa: E402
from starlette.requests import Request  # noqa: E402

from src.api.proxy_identity import (  # noqa: E402
    ProxyIdentitySettings,
    ProxyIdentityVerifier,
    load_proxy_settings,
)
from src.authz.cache import get_cache  # noqa: E402
from src.authz.context import AuthContext  # noqa: E402
from src.core.logging_utils import ConfigurationError  # noqa: E402

from .test_auth_audience_validation import CLIENT_IDS, POOL_ID, auth_module  # noqa: E402
from .test_authz_outcome_matrix import (  # noqa: E402
    CASES,
    CREATOR_SUB,
    OTHER_SUB,
    OPERATIONS,
    PRINCIPALS_BY_NAME,
    FakeService,
    Principal,
    _golden_cells,
    _public_member,
    _run_operation,
    authorization_seams,
    make_record,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent
HEADER = "X-CodeKB-Identity"
ISSUER = "https://proxy.example.com"
AUDIENCE = "codekb"
JWKS_URL = "https://proxy.example.com/.well-known/jwks.json"

PROXY_ENV = {
    "CODEKB_AUTHN_MODE": "proxy_jwt",
    "CODEKB_AUTHN_PROXY_JWKS_URL": JWKS_URL,
    "CODEKB_AUTHN_PROXY_ISSUER": ISSUER,
    "CODEKB_AUTHN_PROXY_AUDIENCE": AUDIENCE,
}

SETTINGS = ProxyIdentitySettings(
    header=HEADER,
    jwks_url=JWKS_URL,
    issuer=ISSUER,
    audience=AUDIENCE,
    subject_claim="sub",
    email_claim="email",
    groups_claim="groups",
    algorithms=("RS256", "ES256"),
)


@pytest.fixture(scope="module")
def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def other_rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def ec_key():
    return ec.generate_private_key(ec.SECP256R1())


class FakeJwksClient:
    """Resolves every token to one public key, or to none (an unknown key id)."""

    def __init__(self, private_key=None):
        self.public_key = private_key.public_key() if private_key else None

    def get_signing_key_from_jwt(self, token):
        if self.public_key is None:
            raise LookupError("unknown kid")
        return SimpleNamespace(key=self.public_key)

    def fetch_data(self):
        if self.public_key is None:
            raise OSError("key set unreachable")


def claims(**overrides):
    now = int(time.time())
    base = {
        "sub": "user-1",
        "email": "user-1@example.com",
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now - 5,
        "exp": now + 300,
    }
    base.update(overrides)
    return {name: value for name, value in base.items() if value is not None}


def sign(payload, key, algorithm="RS256"):
    return jwt.encode(payload, key, algorithm=algorithm, headers={"kid": "k1"})


def request_with(headers: dict[str, str]) -> Request:
    raw = [(name.lower().encode(), value.encode()) for name, value in headers.items()]
    return Request({"type": "http", "method": "GET", "path": "/api/spaces", "headers": raw})


def verifier_for(private_key=None, settings=SETTINGS) -> ProxyIdentityVerifier:
    return ProxyIdentityVerifier(settings, jwks_client=FakeJwksClient(private_key))


@pytest.fixture(autouse=True)
def reset_refresh_limit():
    from src.api import auth

    with patch.object(auth, "_last_jwks_refresh_time", 0.0):
        yield


def rejected_reasons(caplog) -> list[str]:
    return [
        record.getMessage().split("reason=")[1]
        for record in caplog.records
        if record.getMessage().startswith("proxy_identity.rejected")
    ]


# ── Verification ──────────────────────────────────────────────────────────


def test_valid_token_becomes_the_identity(rsa_key):
    token = sign(claims(groups=["maintainers", "readers"]), rsa_key)

    identity = verifier_for(rsa_key).identity_from_request(request_with({HEADER: token}))

    assert (identity.sub, identity.email) == ("user-1", "user-1@example.com")
    assert identity.groups == ("maintainers", "readers")


def test_es256_token_is_accepted(ec_key):
    token = sign(claims(), ec_key, "ES256")

    identity = verifier_for(ec_key).identity_from_request(request_with({HEADER: token}))

    assert identity.sub == "user-1"


def test_email_falls_back_to_the_subject(rsa_key):
    token = sign(claims(email=None), rsa_key)

    identity = verifier_for(rsa_key).identity_from_request(request_with({HEADER: token}))

    assert identity.email == "user-1"


def test_claim_names_are_configurable(rsa_key):
    settings = ProxyIdentitySettings(
        **{**SETTINGS.__dict__, "subject_claim": "uid", "email_claim": "mail", "groups_claim": "g"}
    )
    token = sign(claims(sub=None, uid="u-9", mail="u9@example.com", g=["ops"]), rsa_key)

    identity = verifier_for(rsa_key, settings).identity_from_request(request_with({HEADER: token}))

    assert (identity.sub, identity.email, identity.groups) == ("u-9", "u9@example.com", ("ops",))


@pytest.mark.parametrize("groups", ["ops", ["ops", 3], {"ops": True}, None])
def test_groups_that_are_not_a_list_of_strings_grant_no_group(rsa_key, groups):
    token = sign(claims(groups=groups), rsa_key)

    identity = verifier_for(rsa_key).identity_from_request(request_with({HEADER: token}))

    assert identity.groups == ()


def test_audience_may_be_a_list_containing_the_configured_one(rsa_key):
    token = sign(claims(aud=["other", AUDIENCE]), rsa_key)

    assert verifier_for(rsa_key).identity_from_request(request_with({HEADER: token}))


def test_missing_header_is_refused(rsa_key, caplog):
    caplog.set_level(logging.WARNING)

    assert verifier_for(rsa_key).identity_from_request(request_with({})) is None
    assert rejected_reasons(caplog) == ["missing_header"]


def token_cases(rsa_key, other_rsa_key):
    now = int(time.time())
    return {
        "bad_signature": sign(claims(), other_rsa_key),
        "expired": sign(claims(exp=now - 300), rsa_key),
        "wrong_issuer": sign(claims(iss="https://elsewhere.example.com"), rsa_key),
        "wrong_audience": sign(claims(aud="another-service"), rsa_key),
        "missing_subject": sign(claims(sub=None), rsa_key),
        "invalid_token": sign(claims(nbf=now + 3600), rsa_key),
    }


@pytest.mark.parametrize(
    "reason",
    [
        "bad_signature",
        "expired",
        "wrong_issuer",
        "wrong_audience",
        "missing_subject",
        "invalid_token",
    ],
)
def test_token_that_fails_verification_is_refused_with_its_reason(
    reason, rsa_key, other_rsa_key, caplog
):
    caplog.set_level(logging.DEBUG)
    token = token_cases(rsa_key, other_rsa_key)[reason]

    identity = verifier_for(rsa_key).identity_from_request(request_with({HEADER: token}))

    assert identity is None
    assert rejected_reasons(caplog) == [reason]
    assert token not in caplog.text
    assert token.split(".")[1] not in caplog.text


def test_token_without_an_expiry_is_refused(rsa_key):
    token = sign(claims(exp=None), rsa_key)

    assert verifier_for(rsa_key).identity_from_request(request_with({HEADER: token})) is None


def test_hs256_token_is_refused_before_any_key_lookup(rsa_key, caplog):
    caplog.set_level(logging.WARNING)
    forged = sign(claims(), "a-shared-secret-of-sufficient-length-0123", "HS256")

    assert verifier_for(rsa_key).identity_from_request(request_with({HEADER: forged})) is None
    assert rejected_reasons(caplog) == ["bad_algorithm"]


def test_unsigned_token_is_refused(rsa_key, caplog):
    caplog.set_level(logging.WARNING)
    unsigned = jwt.encode(claims(), None, algorithm="none")

    assert verifier_for(rsa_key).identity_from_request(request_with({HEADER: unsigned})) is None
    assert rejected_reasons(caplog) == ["bad_algorithm"]


def test_algorithm_outside_the_configured_list_is_refused(rsa_key, caplog):
    caplog.set_level(logging.WARNING)
    settings = ProxyIdentitySettings(**{**SETTINGS.__dict__, "algorithms": ("ES256",)})
    token = sign(claims(), rsa_key)

    assert (
        verifier_for(rsa_key, settings).identity_from_request(request_with({HEADER: token})) is None
    )
    assert rejected_reasons(caplog) == ["bad_algorithm"]


def test_garbage_in_the_header_is_refused(rsa_key, caplog):
    caplog.set_level(logging.WARNING)

    assert verifier_for(rsa_key).identity_from_request(request_with({HEADER: "not-a-jwt"})) is None
    assert rejected_reasons(caplog) == ["invalid_token"]


def test_unknown_key_or_unreachable_key_set_is_refused(rsa_key, caplog):
    caplog.set_level(logging.WARNING)
    token = sign(claims(), rsa_key)

    assert verifier_for(None).identity_from_request(request_with({HEADER: token})) is None
    assert rejected_reasons(caplog) == ["unknown_key"]


def test_token_is_never_logged_on_success(rsa_key, caplog):
    caplog.set_level(logging.DEBUG)
    token = sign(claims(), rsa_key)

    assert verifier_for(rsa_key).identity_from_request(request_with({HEADER: token}))
    assert token not in caplog.text
    assert "user-1@example.com" not in caplog.text


# ── Settings ──────────────────────────────────────────────────────────────


@contextmanager
def proxy_environment(**env):
    """Resolve settings from a clean environment plus ``env`` (None unsets a name)."""
    with patch.dict(os.environ):
        for name in [name for name in os.environ if name.startswith("CODEKB_AUTHN_")]:
            del os.environ[name]
        for name, value in env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        yield


@contextmanager
def proxy_auth(**env):
    """``src.api.auth`` reloaded in proxy_jwt mode (override or unset any name via ``env``)."""
    with proxy_environment(**{**PROXY_ENV, **env}):
        with auth_module(**{"CODEKB_REQUIRE_AUTHENTICATION": "true", **env}) as auth:
            yield auth


def test_settings_resolve_from_the_environment_with_defaults():
    with proxy_auth() as auth:
        settings = auth._proxy_settings
    assert settings == ProxyIdentitySettings(
        header="X-CodeKB-Identity",
        jwks_url=JWKS_URL,
        issuer=ISSUER,
        audience=AUDIENCE,
        subject_claim="sub",
        email_claim="email",
        groups_claim="groups",
        algorithms=("RS256", "ES256"),
    )


def test_algorithms_come_from_a_comma_separated_variable():
    with proxy_auth(CODEKB_AUTHN_PROXY_ALGORITHMS="ES256, PS256") as auth:
        assert auth._proxy_settings.algorithms == ("ES256", "PS256")


@pytest.mark.parametrize(
    ("missing", "setting"),
    [
        ("CODEKB_AUTHN_PROXY_JWKS_URL", "authn.proxy.jwks_url"),
        ("CODEKB_AUTHN_PROXY_ISSUER", "authn.proxy.issuer"),
        ("CODEKB_AUTHN_PROXY_AUDIENCE", "authn.proxy.audience"),
    ],
)
def test_startup_refuses_a_missing_setting_and_names_it(missing, setting):
    with pytest.raises(ConfigurationError, match=setting):
        with proxy_auth(**{missing: None}):
            pass


@pytest.mark.parametrize(
    "overrides",
    [
        {"CODEKB_AUTHN_PROXY_JWKS_URL": "http://proxy.example.com/jwks.json"},
        {"CODEKB_AUTHN_PROXY_HEADER": "X-User-Identity"},
        {"CODEKB_AUTHN_PROXY_HEADER": "x-user-identity"},
        {"CODEKB_AUTHN_PROXY_ALGORITHMS": "none"},
        {"CODEKB_AUTHN_PROXY_ALGORITHMS": "RS256,HS256"},
        {"CODEKB_AUTHN_PROXY_ALGORITHMS": ""},
    ],
)
def test_startup_refuses_an_invalid_setting(overrides):
    with pytest.raises(ConfigurationError):
        with proxy_auth(**overrides):
            pass


def test_startup_refusal_never_prints_a_setting_value():
    secret_looking = "http://internal-host.example.com/secret-path"
    with pytest.raises(ConfigurationError) as refusal:
        with proxy_auth(CODEKB_AUTHN_PROXY_JWKS_URL=secret_looking):
            pass
    assert "secret-path" not in str(refusal.value)


def test_startup_refuses_when_authentication_is_not_required():
    with pytest.raises(ConfigurationError, match="require_authentication"):
        with proxy_auth(CODEKB_REQUIRE_AUTHENTICATION="false"):
            pass


def test_startup_refuses_an_unknown_mode():
    with pytest.raises(ConfigurationError, match="authn.mode"):
        with proxy_auth(CODEKB_AUTHN_MODE="proxy"):
            pass


def test_proxy_settings_loader_reads_the_loaded_configuration():
    with proxy_auth():
        assert load_proxy_settings() == SETTINGS


# ── Mode switch ───────────────────────────────────────────────────────────


def with_key(auth, private_key):
    auth._proxy_verifier = verifier_for(private_key, auth._proxy_settings)
    return auth


def test_proxy_mode_enforces_without_cognito_and_is_not_misconfigured():
    with proxy_auth() as auth:
        assert auth.authentication_mode() == "proxy_jwt"
        assert auth.is_auth_enforced() is True
        assert auth.is_auth_misconfigured() is False
        assert auth.is_mcp_oauth_configured() is False


def test_proxy_mode_does_not_start_cognito_even_when_it_is_configured():
    with proxy_auth(
        CODEKB_COGNITO_USER_POOL_ID=POOL_ID, CODEKB_COGNITO_APP_CLIENT_IDS=CLIENT_IDS
    ) as auth:
        assert auth._jwks_client is None
        assert auth.is_mcp_oauth_configured() is False


def test_proxy_mode_identity_comes_only_from_the_header(rsa_key):
    token = sign(claims(), rsa_key)
    with proxy_auth() as auth:
        with_key(auth, rsa_key)
        user = auth.get_current_user(request_with({HEADER: token}))
        assert user.sub == "user-1"
        assert auth.get_current_user(request_with({})) is None


def test_bearer_token_is_ignored_in_proxy_mode(rsa_key):
    token = sign(claims(), rsa_key)
    with proxy_auth() as auth:
        with_key(auth, rsa_key)
        assert auth.get_current_user(request_with({"Authorization": f"Bearer {token}"})) is None
        assert auth.get_current_user(request_with({"Authorization": token})) is None


def test_local_dev_identity_header_is_ignored_in_proxy_mode(rsa_key):
    with proxy_auth() as auth:
        with_key(auth, rsa_key)
        assert auth.get_current_user(request_with({"X-User-Identity": "attacker"})) is None


def test_a_bearer_token_does_not_override_a_bad_header(rsa_key, other_rsa_key):
    forged = sign(claims(), other_rsa_key)
    good = sign(claims(), rsa_key)
    with proxy_auth() as auth:
        with_key(auth, rsa_key)
        request = request_with({HEADER: forged, "Authorization": f"Bearer {good}"})
        assert auth.get_current_user(request) is None


def test_cognito_mode_ignores_the_proxy_header(rsa_key):
    token = sign(claims(), rsa_key)
    with proxy_environment():
        with auth_module(
            CODEKB_COGNITO_USER_POOL_ID=POOL_ID,
            CODEKB_COGNITO_APP_CLIENT_IDS=CLIENT_IDS,
            CODEKB_AUTHN_PROXY_JWKS_URL=JWKS_URL,
            CODEKB_AUTHN_PROXY_ISSUER=ISSUER,
            CODEKB_AUTHN_PROXY_AUDIENCE=AUDIENCE,
        ) as auth:
            assert auth.authentication_mode() == "cognito"
            assert auth._proxy_verifier is None
            assert auth.get_current_user(request_with({HEADER: token})) is None


def test_local_dev_mode_ignores_the_proxy_header(rsa_key):
    token = sign(claims(), rsa_key)
    with proxy_environment():
        with auth_module(CODEKB_REQUIRE_AUTHENTICATION="false") as auth:
            assert auth._proxy_verifier is None
            assert auth.get_current_user(request_with({HEADER: token})) is None


def test_default_mode_is_cognito():
    with proxy_environment(), auth_module() as auth:
        assert auth.authentication_mode() == "cognito"


def test_audit_actor_records_the_proxy_mode(rsa_key):
    from src.api.audit_changes import actor_from_request

    token = sign(claims(), rsa_key)
    with proxy_auth() as auth:
        with_key(auth, rsa_key)
        actor = actor_from_request(request_with({HEADER: token}))

    assert (actor.subject, actor.auth_mode) == ("user-1", "proxy_jwt")


# ── Authorization is unchanged ────────────────────────────────────────────


def proxy_context(auth, private_key, principal: Principal, service) -> AuthContext:
    token = sign(claims(sub=principal.sub, email=principal.email), private_key)
    with_key(auth, private_key)
    request = request_with({HEADER: token})
    identity = auth.get_current_user(request)
    return AuthContext.from_identity(identity, service=service)


def test_valid_proxy_jwt_lists_only_readable_spaces(rsa_key):
    private = make_record("private", OTHER_SUB)
    service = FakeService([private, _public_member()])
    with proxy_auth() as auth:
        for principal_name, expected in (
            ("none", {"public-member"}),
            ("read", {"target", "public-member"}),
        ):
            principal = PRINCIPALS_BY_NAME[principal_name]
            get_cache().clear()
            context = proxy_context(auth, rsa_key, principal, service)
            with authorization_seams(principal, provider_down=False):
                listed = {summary["space_id"] for summary in context.visible_spaces()}
            get_cache().clear()
            assert listed == expected


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize(("principal_name", "visibility"), CASES)
def test_authorization_matrix_is_unchanged_for_proxy_identities(
    rsa_key, principal_name, visibility, operation
):
    principal = PRINCIPALS_BY_NAME[principal_name]
    creator_sub = principal.sub if principal_name == "creator" else OTHER_SUB
    if visibility in ("zip", "unresolved"):
        creator_sub = CREATOR_SUB
    record = make_record(visibility, creator_sub)
    service = FakeService([record, _public_member()])
    expected = _golden_cells()[f"{principal_name}|{visibility}|{operation}"]
    with proxy_auth() as auth:
        context = proxy_context(auth, rsa_key, principal, service)
        get_cache().clear()
        try:
            with authorization_seams(principal, visibility == "provider_unreachable"):
                actual = _run_operation(operation, context, service, record)
        except Exception as denial:
            actual = f"deny:{type(denial).__name__}"
        finally:
            get_cache().clear()
    assert actual == expected


# ── The running application ───────────────────────────────────────────────

APP_PROBE = """
import json
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient
import jwt, time
from src.api import auth
from types import SimpleNamespace

key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

class Keys:
    def get_signing_key_from_jwt(self, token):
        return SimpleNamespace(key=key.public_key())
    def fetch_data(self):
        pass

if auth._proxy_verifier is not None:
    auth._proxy_verifier._jwks_client = Keys()
from src.api.app import app

now = int(time.time())
good = jwt.encode(
    {"sub": "u", "iss": "https://proxy.example.com", "aud": "codekb", "exp": now + 300},
    key, algorithm="RS256", headers={"kid": "k"},
)
bad = good[:-4] + ("AAAA" if not good.endswith("AAAA") else "BBBB")
header = "X-CodeKB-Identity"
# No lifespan: its start-up sweep of the shared source cache would delete other runs' clones.
client = TestClient(app, raise_server_exceptions=False)
results = {
    "no header /api": client.get("/api/spaces").status_code,
    "no header /mcp": client.post("/mcp", json={}).status_code,
    "bad signature": client.get("/api/spaces", headers={header: bad}).status_code,
    "bearer only": client.get("/api/spaces", headers={"Authorization": "Bearer " + good}).status_code,
    "plain identity": client.get("/api/spaces", headers={"X-User-Identity": "x"}).status_code,
    "health": client.get("/api/health").status_code,
    "good header": client.get("/api/config", headers={header: good}).status_code,
}
print("RESULTS=" + json.dumps(results))
"""


def run_app_probe(extra_env: dict[str, str]) -> dict[str, int]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("CODEKB_COGNITO_", "CODEKB_AUTHN_")) and key != "CODEKB_REQUIRE_AUTH"
    }
    env.update(
        CODEKB_REQUIRE_AUTHENTICATION="true",
        CODEKB_REQUIRE_AUTHORIZATION="false",
        PYTHONPATH=str(BACKEND_DIR),
        OTEL_LOGS_EXPORTER=env.get("OTEL_LOGS_EXPORTER", "none"),
        CODEKB_BEDROCK_GUARDRAIL_ENABLED=env.get("CODEKB_BEDROCK_GUARDRAIL_ENABLED", "false"),
        CODEKB_LLM_STARTUP_CHECK=env.get("CODEKB_LLM_STARTUP_CHECK", "false"),
        **extra_env,
    )
    done = subprocess.run(
        [sys.executable, "-c", APP_PROBE],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(line for line in done.stdout.splitlines() if line.startswith("RESULTS="))
    return json.loads(line.removeprefix("RESULTS="))


def test_running_app_refuses_every_request_without_a_valid_proxy_identity():
    assert run_app_probe(PROXY_ENV) == {
        "no header /api": 401,
        "no header /mcp": 401,
        "bad signature": 401,
        "bearer only": 401,
        "plain identity": 401,
        "health": 200,
        "good header": 200,
    }


def test_running_app_in_cognito_mode_ignores_the_proxy_header():
    results = run_app_probe(
        {
            "CODEKB_COGNITO_USER_POOL_ID": POOL_ID,
            "CODEKB_COGNITO_APP_CLIENT_IDS": CLIENT_IDS,
            "CODEKB_AUTHN_PROXY_JWKS_URL": JWKS_URL,
            "CODEKB_AUTHN_PROXY_ISSUER": ISSUER,
            "CODEKB_AUTHN_PROXY_AUDIENCE": AUDIENCE,
        }
    )

    assert results["good header"] == 401
    assert results["bad signature"] == 401
