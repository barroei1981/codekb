"""Pin the allow and deny outcome of every space and hyperspace authorization decision.

Each cell runs one operation through the real decision point (``ctx.visible_spaces``,
``gate_read``, ``gate_write``, ``hyperspace.check_read``, ``hyperspace.check_write``) for one
principal and one repository kind. Only the seams the existing authz suite already patches are
faked: the authorization switch, KMS, ``provider_for_host``, the credential store and the
provider listing. The outcomes are committed as a golden, so a refactor that moves a decision
point's caller cannot silently turn a deny into an allow.
"""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from src.api.gates import gate_read, gate_write
from src.authz import hyperspace
from src.authz.cache import get_cache
from src.authz.context import AuthContext
from src.authz.errors import AuthzError
from src.authz.repo_key import repo_key
from src.gitcreds.providers import ProviderError

from .characterization import GOLDEN_ROOT, assert_matches_golden

GOLDEN_MODULE = "authz"
GOLDEN_CASE = "outcome_matrix"
CREATOR_SUB = "sub-creator"
OTHER_SUB = "sub-someone-else"
SPACE_URL = "https://github.com/octo/target.git"
PUBLIC_MEMBER_URL = "https://github.com/octo/public-member.git"


@dataclass(frozen=True)
class Principal:
    name: str
    sub: str
    email: str
    permission: dict[str, bool] | None  # provider permission object; None = no token stored


PRINCIPALS = (
    Principal("creator", CREATOR_SUB, "creator@example.com", None),
    Principal("none", "sub-none", "none@example.com", None),
    Principal("read", "sub-read", "read@example.com", {"pull": True}),
    Principal("write", "sub-write", "write@example.com", {"push": True, "pull": True}),
    Principal("maintain", "sub-maintain", "maintain@example.com", {"maintain": True, "pull": True}),
    Principal("admin", "sub-admin", "admin@example.com", {"admin": True, "pull": True}),
)
PRINCIPALS_BY_NAME = {principal.name: principal for principal in PRINCIPALS}

VISIBILITIES = ("public", "private", "provider_unreachable")
EXTRA_ROWS = (
    ("creator", "zip"),
    ("none", "zip"),
    ("creator", "unresolved"),
    ("admin", "unresolved"),
)
OPERATIONS = ("list", "read", "write", "hyperspace_read", "hyperspace_write")
CASES = [(principal.name, visibility) for principal in PRINCIPALS for visibility in VISIBILITIES]
CASES += list(EXTRA_ROWS)


def make_record(visibility: str, creator_sub: str) -> dict[str, Any]:
    record: dict[str, Any] = {"space_id": "target", "created_by_sub": creator_sub}
    if visibility == "zip":
        return {**record, "source_type": "upload"}
    if visibility == "unresolved":
        return {**record, "git_url": SPACE_URL, "authz_unresolved": True}
    stored_visibility = "public" if visibility == "public" else "private"
    return {**record, "git_url": SPACE_URL, "visibility": stored_visibility}


def _public_member() -> dict[str, Any]:
    return {
        "space_id": "public-member",
        "created_by_sub": OTHER_SUB,
        "git_url": PUBLIC_MEMBER_URL,
        "visibility": "public",
    }


class FakeService:
    def __init__(self, records: list[dict[str, Any]]) -> None:
        self._records = {record["space_id"]: record for record in records}

    def list_spaces(self) -> list[dict[str, Any]]:
        return list(self._records.values())

    def read_status(self, space_id: str) -> dict[str, Any] | None:
        return self._records.get(space_id)


@contextmanager
def authorization_seams(principal: Principal, provider_down: bool) -> Iterator[None]:
    store = MagicMock()
    token = "token" if principal.permission is not None else None
    store.get_credential_state.return_value = (False, None, token)
    if provider_down:
        listing = MagicMock(side_effect=ProviderError("provider unreachable"))
    else:
        permissions = principal.permission or {}
        listing = MagicMock(
            return_value={
                repo_key(SPACE_URL): permissions,
                repo_key(PUBLIC_MEMBER_URL): permissions,
            }
        )
    with (
        patch("src.authz.repo_access.require_authorization", return_value=True),
        patch("src.api.gates.require_authorization", return_value=True),
        patch("src.authz.hyperspace.require_authorization", return_value=True),
        patch("src.authz.repo_access._kms_configured", return_value=True),
        patch("src.authz.repo_access.provider_for_host", return_value=object()),
        patch("src.authz.repo_access.GitCredentialStore", return_value=store),
        patch("src.authz.repo_access.list_accessible_repos", listing),
    ):
        yield


def _run_operation(
    operation: str, context: AuthContext, service: FakeService, record: dict[str, Any]
) -> str:
    if operation == "list":
        listed = {summary["space_id"] for summary in context.visible_spaces()}
        return "allow" if record["space_id"] in listed else "hidden"
    with (
        patch("src.api.gates.current_auth_context", return_value=context),
        patch("src.service.codekb_service.CodeKBService.instance", return_value=service),
    ):
        if operation == "read":
            gate_read(record["space_id"], MagicMock())
        elif operation == "write":
            gate_write(record["space_id"], MagicMock())
        elif operation == "hyperspace_read":
            hyperspace.check_read(context, [record, _public_member()])
        else:
            hyperspace.check_write(context, [record, _public_member()])
    return "allow"


def outcome(
    operation: str, principal: Principal, record: dict[str, Any], provider_down: bool
) -> str:
    get_cache().clear()
    service = FakeService([record, _public_member()])
    context = AuthContext(sub=principal.sub, email=principal.email, service=service)
    with authorization_seams(principal, provider_down):
        try:
            return _run_operation(operation, context, service, record)
        except AuthzError as denial:
            return f"deny:{type(denial).__name__}"
        finally:
            get_cache().clear()


def outcome_for_case(operation: str, principal_name: str, visibility: str) -> str:
    principal = PRINCIPALS_BY_NAME[principal_name]
    creator_sub = principal.sub if principal_name == "creator" else OTHER_SUB
    if visibility in ("zip", "unresolved"):
        creator_sub = CREATOR_SUB
    record = make_record(visibility, creator_sub)
    return outcome(operation, principal, record, visibility == "provider_unreachable")


def _cell_key(principal_name: str, visibility: str, operation: str) -> str:
    return f"{principal_name}|{visibility}|{operation}"


def _golden_cells() -> dict[str, str]:
    path = GOLDEN_ROOT / GOLDEN_MODULE / f"{GOLDEN_CASE}.json"
    return json.loads(path.read_text(encoding="utf-8"))["cells"]


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize(("principal_name", "visibility"), CASES)
def test_outcome_cell(principal_name: str, visibility: str, operation: str) -> None:
    expected = _golden_cells()[_cell_key(principal_name, visibility, operation)]
    assert outcome_for_case(operation, principal_name, visibility) == expected


def test_matrix_matches_golden() -> None:
    cells = {
        _cell_key(principal_name, visibility, operation): outcome_for_case(
            operation, principal_name, visibility
        )
        for principal_name, visibility in CASES
        for operation in OPERATIONS
    }
    assert_matches_golden(GOLDEN_MODULE, GOLDEN_CASE, {"schema_version": 1, "cells": cells})


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("principal", PRINCIPALS, ids=lambda principal: principal.name)
def test_provider_unreachable_denies_every_operation(principal: Principal, operation: str) -> None:
    result = outcome_for_case(operation, principal.name, "provider_unreachable")
    assert result != "allow"
    if principal.permission is not None:
        assert result == "deny:AuthorizationUnavailable"


@pytest.mark.parametrize(
    ("principal_name", "visibility", "operation", "expected"),
    [
        ("none", "public", "read", "allow"),
        ("none", "public", "write", "deny:WriteDenied"),
        ("creator", "public", "write", "allow"),
        ("none", "private", "read", "deny:ReadDenied"),
        ("read", "private", "write", "deny:WriteDenied"),
        ("maintain", "private", "write", "allow"),
        ("none", "zip", "read", "deny:ReadDenied"),
        ("creator", "zip", "write", "allow"),
        ("admin", "unresolved", "read", "deny:ReadDenied"),
        ("admin", "provider_unreachable", "read", "deny:AuthorizationUnavailable"),
    ],
)
def test_anchor_outcomes_written_by_hand(
    principal_name: str, visibility: str, operation: str, expected: str
) -> None:
    assert outcome_for_case(operation, principal_name, visibility) == expected
