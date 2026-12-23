"""Space language path patterns API (IFACE-23), and the refresh that applies a change to them."""

import json
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.app import authz_exception_handler
from src.api.gates import gate_read, gate_write
from src.api.routes import space_settings
from src.authz.errors import AuthzError, WriteDenied
from src.core.config import get_config_manager
from src.core.language_patterns import language_patterns_for_refresh
from test import refresh_characterization_support as support
from test.audit_support import entries_for
from test.refresh_characterization_support import (
    GIT_URL,
    TREE_V1,
    create_space_at,
    open_refresh_run,
    read_space_object,
    read_status,
    run_refresh,
    write_status,
)

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)

PYTHON_PATTERN = {"pattern": "SRC/*", "language": "python"}
DEPLOYMENT_PATTERN = {"pattern": "SRC/*", "language": "rexx"}
MEMBER_SOURCE = 'def pay_calculation():\n    """Calculate one pay slip."""\n    return 1\n'


def build_app(*, gates_open: bool) -> FastAPI:
    app = FastAPI()
    app.include_router(space_settings.router, prefix="/api/spaces")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    if gates_open:
        app.dependency_overrides[gate_write] = lambda: None
        app.dependency_overrides[gate_read] = lambda: None
    return app


@pytest.fixture
def client(service):
    with (
        patch.object(auth_mod, "_REQUIRE_AUTH", False),
        patch("src.api.gates.require_authorization", return_value=False),
    ):
        with TestClient(build_app(gates_open=True), raise_server_exceptions=False) as test_client:
            yield test_client


@pytest.fixture
def gated_client(service):
    with (
        patch.object(auth_mod, "_REQUIRE_AUTH", False),
        patch("src.api.gates.require_authorization", return_value=True),
    ):
        with TestClient(build_app(gates_open=False), raise_server_exceptions=False) as test_client:
            yield test_client


@pytest.fixture
def space_id() -> str:
    return f"patterns-{uuid4().hex[:12]}"


def seed_space(service, space_id: str, **changes) -> None:
    write_status(
        service,
        space_id,
        {"space_id": space_id, "status": "READY", "git_url": GIT_URL, **changes},
    )


def url(space_id: str) -> str:
    return f"/api/spaces/{space_id}/language-patterns"


def test_get_lists_deployment_and_space_patterns_and_languages(service, client, space_id):
    seed_space(
        service,
        space_id,
        language_path_patterns=[DEPLOYMENT_PATTERN],
        space_language_patterns=[PYTHON_PATTERN],
    )

    body = client.get(url(space_id)).json()

    assert body["deployment"] == [DEPLOYMENT_PATTERN]
    assert body["space"] == [PYTHON_PATTERN]
    assert body["editable"] is True
    assert body["languages"] == sorted(body["languages"])
    assert {"python", "rexx", "cobol"} <= set(body["languages"])


def test_existing_space_without_field_unchanged(service, client, space_id, monkeypatch):
    analysis = get_config_manager()._config["analysis"]
    monkeypatch.setitem(analysis, "language_path_patterns", [DEPLOYMENT_PATTERN])
    seed_space(service, space_id)

    body = client.get(url(space_id)).json()

    assert body["deployment"] == [] and body["space"] == []
    assert language_patterns_for_refresh(read_status(service, space_id)) == []


def test_get_unknown_space_is_404(client, space_id):
    assert client.get(url(space_id)).status_code == 404


def test_get_is_not_editable_for_a_read_only_caller(service, gated_client, space_id):
    seed_space(service, space_id)

    with (
        patch("src.api.gates.current_auth_context"),
        patch("src.api.gates.repo_access.can_read"),
        patch("src.api.gates.repo_access.can_write", side_effect=WriteDenied()),
    ):
        response = gated_client.get(url(space_id))

    assert response.status_code == 200
    assert response.json()["editable"] is False


def test_put_saves_and_keeps_the_other_status_fields(service, client, space_id):
    seed_space(service, space_id, component_count=7)

    response = client.put(
        url(space_id), json={"space": [{"pattern": " SRC/* ", "language": "python"}]}
    )

    assert response.status_code == 200
    assert response.json() == {"space": [PYTHON_PATTERN]}
    stored = read_status(service, space_id)
    assert stored["space_language_patterns"] == [PYTHON_PATTERN]
    assert stored["component_count"] == 7
    assert service.space_lock.peek(space_id) is None


def test_put_invalid_returns_422_with_index_and_reason_and_saves_nothing(
    service, client, space_id
):
    seed_space(service, space_id, space_language_patterns=[PYTHON_PATTERN])
    entries = [
        PYTHON_PATTERN,
        {"pattern": "", "language": "python"},
        {"pattern": "!x", "language": "python"},
        {"pattern": "a" * 513, "language": "python"},
        {"pattern": "x", "language": "fortran"},
    ]

    response = client.put(url(space_id), json={"space": entries})

    assert response.status_code == 422
    assert response.json() == {
        "detail": "Some language patterns are invalid; nothing was saved.",
        "invalid_entries": [
            {"index": 1, "reason": "empty"},
            {"index": 2, "reason": "negation_not_allowed"},
            {"index": 3, "reason": "too_long"},
            {"index": 4, "reason": "unknown_language"},
        ],
    }
    assert read_status(service, space_id)["space_language_patterns"] == [PYTHON_PATTERN]
    assert entries_for(service.kb_manager.s3_client, space_id) == []
    assert service.space_lock.peek(space_id) is None


def test_put_more_than_200_patterns_is_refused(service, client, space_id):
    seed_space(service, space_id)

    response = client.put(url(space_id), json={"space": [PYTHON_PATTERN] * 201})

    assert response.json()["invalid_entries"] == [{"index": 200, "reason": "too_many"}]
    assert "space_language_patterns" not in read_status(service, space_id)


def test_put_unknown_space_is_404(client, space_id):
    assert client.put(url(space_id), json={"space": []}).status_code == 404


def test_put_read_only_403(service, gated_client, space_id):
    seed_space(service, space_id)

    with (
        patch("src.api.gates.current_auth_context"),
        patch("src.api.gates.repo_access.can_write", side_effect=WriteDenied()),
    ):
        response = gated_client.put(url(space_id), json={"space": [PYTHON_PATTERN]})

    assert response.status_code == 403
    assert "space_language_patterns" not in read_status(service, space_id)
    entries = entries_for(service.kb_manager.s3_client, space_id)
    assert [(entry["action"], entry["outcome"]) for entry in entries] == [
        ("space.settings.language_patterns", "denied")
    ]


def test_put_while_busy_409(service, client, space_id):
    seed_space(service, space_id)
    holder = service.space_lock.acquire(space_id, "refresh")

    response = client.put(url(space_id), json={"space": [PYTHON_PATTERN]})

    service.space_lock.release(holder)
    assert response.status_code == 409
    assert response.json()["reason"] == "space_busy"
    assert "space_language_patterns" not in read_status(service, space_id)


def test_put_audited_with_before_after(service, client, space_id):
    seed_space(service, space_id, space_language_patterns=[DEPLOYMENT_PATTERN])

    client.put(url(space_id), json={"space": [PYTHON_PATTERN]})

    entries = entries_for(service.kb_manager.s3_client, space_id)
    assert [entry["outcome"] for entry in entries] == ["allowed", "succeeded"]
    assert entries[0]["detail"] == {"before": [DEPLOYMENT_PATTERN], "after": [PYTHON_PATTERN]}


def test_put_of_a_list_too_large_for_the_audit_entry_records_the_counts(
    service, client, space_id
):
    seed_space(service, space_id)
    entries = [{"pattern": f"{'d' * 100}/{number}", "language": "python"} for number in range(40)]

    assert client.put(url(space_id), json={"space": entries}).status_code == 200

    recorded = entries_for(service.kb_manager.s3_client, space_id)[0]["detail"]
    assert recorded == {"before_count": 0, "after_count": 40}


def test_space_patterns_take_precedence_over_deployment():
    patterns = language_patterns_for_refresh(
        {
            "language_path_patterns": [DEPLOYMENT_PATTERN],
            "space_language_patterns": [PYTHON_PATTERN],
        }
    )

    assert [pattern.language for pattern in patterns] == ["python", "rexx"]


def _refreshed_paths(service, space_id, mock_s3vectors, caplog) -> list[str]:
    run = run_refresh(
        service, space_id, open_refresh_run(service, space_id), mock_s3vectors, caplog
    )
    assert run.result.final_error_step is None
    knowledge_base = json.loads(read_space_object(service, space_id, "knowledge_base.json"))
    return [component["file_path"] for component in knowledge_base["components"]]


def test_refresh_language_change_reparses(
    service, client, git_remote, isolated_vector_store, mock_s3vectors, caplog
):
    """A saved change applies to unchanged files, with no new commit."""
    git_remote.commit({**TREE_V1, "SRC/PAYCALC": MEMBER_SOURCE}, "first version")
    space_id = create_space_at(service)

    client.put(url(space_id), json={"space": [PYTHON_PATTERN]})
    added = _refreshed_paths(service, space_id, mock_s3vectors, caplog)
    client.put(url(space_id), json={"space": [{"pattern": "SRC/*", "language": "rexx"}]})
    removed = _refreshed_paths(service, space_id, mock_s3vectors, caplog)

    assert any(path.endswith("SRC/PAYCALC") for path in added)
    assert not any(path.endswith("SRC/PAYCALC") for path in removed)
    assert any(path.endswith("core/pricing.py") for path in removed)
    status = read_status(service, space_id)
    assert status["applied_language_patterns"] == [{"pattern": "SRC/*", "language": "rexx"}]
    assert status["statistics"]["skipped_files"] == {"rexx": 1}
