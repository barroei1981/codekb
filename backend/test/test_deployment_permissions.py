"""Deployment permissions: named rights held by the administrators named in configuration."""

import asyncio
import json
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from src.api.app import authz_exception_handler
from src.api.auth import UserIdentity, _extract_identity
from src.api.gates import gate_permission
from src.authz.deployment_permissions import (
    ALL_PERMISSIONS,
    AUDIT_READ,
    USERS_PURGE,
    has_permission,
    permissions_for,
)
from src.authz.errors import PermissionDenied
from src.authz.startup import validate_authz_startup
from src.core.config import ConfigurationManager
from src.core.logging_utils import ConfigurationError

ADMIN_SUB = "sub-admin"
ADMIN_GROUP = "codekb-admins"


@contextmanager
def configured(subjects=None, groups=None):
    values = {
        "authz.admin_subjects": [] if subjects is None else subjects,
        "authz.admin_groups": [] if groups is None else groups,
    }
    with patch(
        "src.authz.deployment_permissions.get_config",
        side_effect=lambda key, default=None: values.get(key, default),
    ):
        yield


def identity(sub="sub-user", groups=()):
    return UserIdentity(email="user@example.com", sub=sub, groups=tuple(groups))


def test_permission_names():
    assert (AUDIT_READ, USERS_PURGE) == ("audit:read", "users:purge")
    assert ALL_PERMISSIONS == {AUDIT_READ, USERS_PURGE}


def test_empty_config_denies_everyone():
    with configured():
        for permission in ALL_PERMISSIONS:
            assert not has_permission(identity(ADMIN_SUB, [ADMIN_GROUP]), permission)
        assert permissions_for(identity(ADMIN_SUB, [ADMIN_GROUP])) == []


def test_default_configuration_names_nobody():
    manager = ConfigurationManager()
    manager.load_configuration()
    assert manager.get_config_value("authz.admin_subjects") == []
    assert manager.get_config_value("authz.admin_groups") == []


def test_subject_listed_holds_both():
    with configured(subjects=[ADMIN_SUB]):
        assert permissions_for(identity(ADMIN_SUB)) == [AUDIT_READ, USERS_PURGE]
        assert has_permission(identity(ADMIN_SUB), AUDIT_READ)
        assert has_permission(identity(ADMIN_SUB), USERS_PURGE)
        assert not has_permission(identity("someone-else"), AUDIT_READ)


def test_group_listed_holds_both():
    with configured(groups=[ADMIN_GROUP]):
        member = identity(groups=["other", ADMIN_GROUP])
        assert has_permission(member, AUDIT_READ)
        assert has_permission(member, USERS_PURGE)
        assert not has_permission(identity(groups=["other"]), AUDIT_READ)


def test_missing_identity_and_unknown_permission_are_denied():
    with configured(subjects=[ADMIN_SUB]):
        assert not has_permission(None, AUDIT_READ)
        assert permissions_for(None) == []
        assert not has_permission(identity(ADMIN_SUB), "audit:write")


def test_identity_without_sub_never_matches_a_blank_entry():
    with configured(subjects=["", "  "]):
        assert not has_permission(UserIdentity(email="a@example.com"), AUDIT_READ)


def test_configured_names_are_stripped():
    with configured(subjects=[f"  {ADMIN_SUB} "], groups=[f" {ADMIN_GROUP}\n"]):
        assert has_permission(identity(ADMIN_SUB), AUDIT_READ)
        assert has_permission(identity(groups=[ADMIN_GROUP]), AUDIT_READ)


@pytest.mark.parametrize("bad", ["admin", {"a": 1}, [1, 2], ["ok", None]])
def test_configuration_that_is_not_a_list_of_strings_fails_startup(bad):
    with configured(subjects=bad):
        with pytest.raises(ConfigurationError):
            validate_authz_startup()
    with configured(groups=bad):
        with pytest.raises(ConfigurationError):
            validate_authz_startup()


def test_startup_validates_even_when_authorization_is_off():
    with (
        configured(subjects="admin"),
        patch("src.authz.startup.require_authorization", return_value=False),
    ):
        with pytest.raises(ConfigurationError):
            validate_authz_startup()


def test_unknown_permission_name_rejected_at_definition():
    with pytest.raises(ValueError):
        gate_permission("audit:reed")


def request_for(path="/api/audit"):
    request = MagicMock(name="request")
    request.url.path = path
    return request


def test_gate_permission_403_for_non_admin():
    gate = gate_permission(AUDIT_READ)
    with (
        configured(subjects=[ADMIN_SUB]),
        patch("src.api.gates.require_current_user", return_value=identity("sub-user")),
    ):
        with pytest.raises(PermissionDenied) as denied:
            gate(request_for())
    response = asyncio.run(authz_exception_handler(request_for(), denied.value))
    assert response.status_code == 403
    assert json.loads(response.body) == {
        "error": "permission_denied",
        "message": "You do not have the permission this action needs.",
    }


def test_gate_permission_passes_an_administrator():
    gate = gate_permission(USERS_PURGE)
    with (
        configured(subjects=[ADMIN_SUB]),
        patch("src.api.gates.require_current_user", return_value=identity(ADMIN_SUB)),
    ):
        assert gate(request_for()) is None


def test_gate_permission_denial_is_logged_without_the_caller(caplog):
    gate = gate_permission(AUDIT_READ)
    with (
        configured(),
        patch(
            "src.api.gates.require_current_user",
            return_value=identity("sub-secret-subject"),
        ),
        caplog.at_level("WARNING", logger="codekb.api.gates"),
    ):
        with pytest.raises(PermissionDenied):
            gate(request_for("/api/audit"))
    record = next(entry for entry in caplog.records if entry.getMessage() == "permission denied")
    assert (record.permission, record.path) == (AUDIT_READ, "/api/audit")
    assert "sub-secret-subject" not in caplog.text
    assert "user@example.com" not in caplog.text


def run_config_route(caller):
    from src.api.routes import config as config_route

    with (
        patch.object(config_route, "require_current_user", return_value=caller),
        patch.object(config_route, "_infrastructure_status", return_value={}),
        patch.object(config_route, "_models", return_value={}),
    ):
        return asyncio.run(config_route.get_settings(request_for("/api/config")))


def test_config_route_lists_caller_permissions():
    with configured(subjects=[ADMIN_SUB]):
        assert run_config_route(identity(ADMIN_SUB))["permissions"] == [AUDIT_READ, USERS_PURGE]
        assert run_config_route(identity("sub-user"))["permissions"] == []


def test_groups_claim_is_read_from_a_verified_token():
    claims = {"email": "a@example.com", "sub": "s", "email_verified": True}
    claims["cognito:groups"] = ["one", "two"]
    assert _extract_identity(claims, verified=True).groups == ("one", "two")


def test_groups_claim_on_an_access_token_is_read():
    claims = {"username": "idp_a", "sub": "s", "cognito:groups": ["one"]}
    assert _extract_identity(claims, verified=True).groups == ("one",)


@pytest.mark.parametrize("claim", ["admins", {"a": 1}, 7, [1, 2], ["ok", 3], None])
def test_groups_claim_non_list_ignored(claim):
    claims = {"email": "a@example.com", "sub": "s", "email_verified": True}
    claims["cognito:groups"] = claim
    assert _extract_identity(claims, verified=True).groups == ()


def test_groups_claim_of_an_unverified_token_is_ignored():
    claims = {"email": "a@example.com", "sub": "s", "cognito:groups": [ADMIN_GROUP]}
    assert _extract_identity(claims).groups == ()


class TestAdminEnvironmentVariables:
    def test_subjects_and_groups_are_read_as_lists(self, monkeypatch):
        monkeypatch.setenv("CODEKB_ADMIN_SUBJECTS", "sub-1, sub-2\nsub-3")
        monkeypatch.setenv("CODEKB_ADMIN_GROUPS", "team-a,team-b")
        manager = ConfigurationManager()
        manager.load_configuration()
        assert manager.get_config_value("authz.admin_subjects") == ["sub-1", "sub-2", "sub-3"]
        assert manager.get_config_value("authz.admin_groups") == ["team-a", "team-b"]

    def test_unset_leaves_nobody_an_administrator(self, monkeypatch):
        monkeypatch.delenv("CODEKB_ADMIN_SUBJECTS", raising=False)
        monkeypatch.delenv("CODEKB_ADMIN_GROUPS", raising=False)
        manager = ConfigurationManager()
        manager.load_configuration()
        assert manager.get_config_value("authz.admin_subjects") == []
        assert manager.get_config_value("authz.admin_groups") == []
