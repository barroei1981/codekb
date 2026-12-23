"""Space ignore patterns API: what applies to a space by source, and replacing the space-level list."""

import json
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
import src.core.config as config_module
from src.api.app import authz_exception_handler
from src.api.gates import gate_read, gate_write
from src.api.routes import space_settings
from src.api.routes.analysis import AnalysisStatus
from src.authz.errors import AuthzError, ReadDenied, WriteDenied
from src.core.codekb_ignore import ignore_set_for_refresh
from src.core.config import ConfigurationManager
from src.service.space_settings import InvalidIgnorePatterns, validate_space_ignore_patterns
from test import refresh_characterization_support as support
from test.audit_support import entries_for
from test.refresh_characterization_support import (
    GIT_URL,
    TREE_V1,
    TREE_V2_CHANGES,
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
    return f"settings-{uuid4().hex[:12]}"


def seed_space(service, space_id: str, **changes) -> None:
    write_status(
        service,
        space_id,
        {"space_id": space_id, "status": "READY", "git_url": GIT_URL, **changes},
    )


def url(space_id: str) -> str:
    return f"/api/spaces/{space_id}/ignore-patterns"


def test_get_lists_the_three_sources(service, client, space_id):
    seed_space(
        service,
        space_id,
        exclude_patterns=["node_modules"],
        repository_ignore_patterns=["generated/"],
        space_ignore_patterns=["!generated/keep.py"],
    )

    response = client.get(url(space_id))

    assert response.status_code == 200
    assert response.json() == {
        "deployment": ["node_modules"],
        "repository": ["generated/"],
        "space": ["!generated/keep.py"],
        "editable": True,
        "applies_from": "next_refresh",
    }


def test_get_of_a_space_without_recorded_patterns_shows_the_legacy_deployment_list(
    service, client, space_id
):
    seed_space(service, space_id)

    body = client.get(url(space_id)).json()

    assert body["deployment"] and body["repository"] == [] and body["space"] == []


def test_get_unknown_space_is_404(client, space_id):
    response = client.get(url(space_id))

    assert response.status_code == 404
    assert response.json()["detail"] == f"Space not found: {space_id}"


def test_get_without_read_access_is_refused(service, gated_client, space_id):
    seed_space(service, space_id, space_ignore_patterns=["secret/"])

    with (
        patch("src.api.gates.current_auth_context"),
        patch("src.api.gates.repo_access.can_read", side_effect=ReadDenied()),
    ):
        response = gated_client.get(url(space_id))

    assert response.status_code == ReadDenied.http_status
    assert "secret/" not in response.text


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


def test_put_saves_the_effective_lines_and_answers_the_view(service, client, space_id):
    seed_space(service, space_id)

    response = client.put(url(space_id), json={"space": ["# why", "", "docs/", " !docs/keep.md "]})

    assert response.status_code == 200
    assert response.json()["space"] == ["docs/", "!docs/keep.md"]
    assert read_status(service, space_id)["space_ignore_patterns"] == ["docs/", "!docs/keep.md"]


def test_put_the_same_list_twice_is_idempotent(service, client, space_id):
    seed_space(service, space_id)

    first = client.put(url(space_id), json={"space": ["docs/"]})
    second = client.put(url(space_id), json={"space": ["docs/"]})

    assert first.json() == second.json()
    assert read_status(service, space_id)["space_ignore_patterns"] == ["docs/"]


def test_put_keeps_the_other_status_fields(service, client, space_id):
    seed_space(service, space_id, component_count=7)

    client.put(url(space_id), json={"space": ["docs/"]})

    assert read_status(service, space_id)["component_count"] == 7


def test_put_survives_a_status_write_by_another_writer(service, client, space_id):
    seed_space(service, space_id)
    real_read = service._read_status_with_etag
    interfered = []

    def read_then_interfere(requested):
        status, etag = real_read(requested)
        if not interfered:
            interfered.append(True)
            write_status(service, requested, {**status, "note": "written meanwhile"})
        return status, etag

    with patch.object(service, "_read_status_with_etag", read_then_interfere):
        response = client.put(url(space_id), json={"space": ["docs/"]})

    assert response.status_code == 200
    stored = read_status(service, space_id)
    assert stored["note"] == "written meanwhile"
    assert stored["space_ignore_patterns"] == ["docs/"]


def test_put_invalid_lines_are_422_with_their_numbers_and_save_nothing(service, client, space_id):
    seed_space(service, space_id, space_ignore_patterns=["old/"])

    response = client.put(
        url(space_id), json={"space": ["docs/", "[ab].py", "ok.py", "../up", "x\ty\x00"]}
    )

    assert response.status_code == 422
    body = response.json()
    assert body["detail"] == "Invalid ignore patterns"
    assert body["invalid_lines"] == [
        {"line": 2, "reason": "character classes are not supported"},
        {"line": 4, "reason": "'..' segments are not supported"},
        {"line": 5, "reason": "control characters are not allowed"},
    ]
    assert read_status(service, space_id)["space_ignore_patterns"] == ["old/"]
    assert entries_for(service.kb_manager.s3_client, space_id) == []
    assert service.space_lock.peek(space_id) is None


def test_put_more_than_the_limit_of_lines_is_refused(service, client, space_id):
    seed_space(service, space_id)

    response = client.put(url(space_id), json={"space": ["a"] * 201})

    assert response.status_code == 422
    assert "space_ignore_patterns" not in read_status(service, space_id)


def test_put_a_line_over_the_length_limit_is_refused(service, client, space_id):
    seed_space(service, space_id)

    response = client.put(url(space_id), json={"space": ["a" * 513]})

    assert response.status_code == 422
    assert "space_ignore_patterns" not in read_status(service, space_id)


def test_put_unknown_space_is_404_and_takes_no_lock(service, client, space_id):
    response = client.put(url(space_id), json={"space": ["docs/"]})

    assert response.status_code == 404
    assert service.space_lock.peek(space_id) is None


def test_put_read_only_is_403_and_saves_nothing(service, gated_client, space_id):
    seed_space(service, space_id)

    with (
        patch("src.api.gates.current_auth_context"),
        patch("src.api.gates.repo_access.can_write", side_effect=WriteDenied()),
    ):
        response = gated_client.put(url(space_id), json={"space": ["docs/"]})

    assert response.status_code == 403
    assert "space_ignore_patterns" not in read_status(service, space_id)
    entries = entries_for(service.kb_manager.s3_client, space_id)
    assert [(e["action"], e["outcome"]) for e in entries] == [
        ("space.settings.ignore_patterns", "denied")
    ]


def test_put_busy_space_is_409_space_busy(service, client, space_id):
    seed_space(service, space_id)
    holder = service.space_lock.acquire(space_id, "refresh")

    response = client.put(url(space_id), json={"space": ["docs/"]})

    service.space_lock.release(holder)
    assert response.status_code == 409
    assert response.json()["reason"] == "space_busy"
    assert response.json()["operation"] == "refresh"
    assert "space_ignore_patterns" not in read_status(service, space_id)


def test_put_writes_allowed_and_succeeded_entries_with_the_count_only(service, client, space_id):
    seed_space(service, space_id)

    client.put(url(space_id), json={"space": ["secret-dir/", "!secret-dir/a.py"]})

    entries = entries_for(service.kb_manager.s3_client, space_id)
    assert [(e["action"], e["outcome"]) for e in entries] == [
        ("space.settings.ignore_patterns", "allowed"),
        ("space.settings.ignore_patterns", "succeeded"),
    ]
    assert entries[0]["detail"] == {"count": 2}
    assert "secret-dir" not in json.dumps(entries)


def test_put_releases_the_lock(service, client, space_id):
    seed_space(service, space_id)

    client.put(url(space_id), json={"space": ["docs/"]})

    assert service.space_lock.peek(space_id) is None


def test_the_next_refresh_applies_the_saved_patterns(
    service, client, git_remote, isolated_vector_store, mock_s3vectors, caplog
):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    assert client.put(url(space_id), json={"space": ["core/tax.py"]}).status_code == 200
    git_remote.commit(TREE_V2_CHANGES, "modify, add and remove one file")
    prior_status = open_refresh_run(service, space_id)

    run = run_refresh(service, space_id, prior_status, mock_s3vectors, caplog)

    assert run.result.final_error_step is None
    knowledge_base = json.loads(read_space_object(service, space_id, "knowledge_base.json"))
    paths = [component["file_path"] for component in knowledge_base["components"]]
    assert any(path.endswith("core/pricing.py") for path in paths)
    assert not any(path.endswith("core/tax.py") for path in paths)
    assert read_status(service, space_id)["space_ignore_patterns"] == ["core/tax.py"]


def test_saved_patterns_reach_the_matcher_of_the_next_refresh(service, client, space_id, tmp_path):
    seed_space(service, space_id, exclude_patterns=[])
    client.put(url(space_id), json={"space": ["generated/", "!generated/keep.py"]})

    ignore_set = ignore_set_for_refresh(read_status(service, space_id), tmp_path)

    assert ignore_set.decide("generated/a.py", is_dir=False)
    assert not ignore_set.decide("generated/keep.py", is_dir=False)


def test_validation_names_each_rejected_entry_by_its_position():
    with pytest.raises(InvalidIgnorePatterns) as rejected:
        validate_space_ignore_patterns(["fine", "a\nb", "[x]"])

    assert [(error.line, error.reason) for error in rejected.value.errors] == [
        (2, "control characters are not allowed"),
        (3, "character classes are not supported"),
    ]


def test_validation_returns_negations_and_escapes_as_written():
    assert validate_space_ignore_patterns(["\\#hash", "!keep", "#c"]) == ["\\#hash", "!keep"]


CHOSEN_MODEL = "eu.anthropic.claude-haiku-5-5"
REFUSED_MODEL = "eu.anthropic.claude-sonnet-5-5"
SETTINGS_ACTION = "space.settings.model"


def settings_url(space_id: str) -> str:
    return f"/api/spaces/{space_id}/settings"


@pytest.fixture
def chosen_model_allowed(monkeypatch):
    monkeypatch.setenv("CODEKB_LLM_ALLOWED_MODELS", CHOSEN_MODEL)
    manager = ConfigurationManager()
    manager.load_configuration()
    monkeypatch.setattr(config_module, "_config_manager", manager)


def test_put_model_saves_it_and_names_the_model_runs_use(
    service, client, chosen_model_allowed, space_id
):
    seed_space(service, space_id)

    response = client.put(settings_url(space_id), json={"model_id": CHOSEN_MODEL})

    assert response.status_code == 200
    assert response.json() == {"model_id": CHOSEN_MODEL, "effective_model_id": CHOSEN_MODEL}
    assert read_status(service, space_id)["model_id"] == CHOSEN_MODEL
    assert AnalysisStatus.model_validate(service.get_analysis_status(space_id)).model_id == (
        CHOSEN_MODEL
    )


def test_put_null_clears_the_choice_and_names_the_deployment_default(
    service, client, chosen_model_allowed, space_id
):
    seed_space(service, space_id, model_id=CHOSEN_MODEL, component_count=3)

    response = client.put(settings_url(space_id), json={"model_id": None})

    body = response.json()
    assert (response.status_code, body["model_id"]) == (200, None)
    assert body["effective_model_id"] not in (None, CHOSEN_MODEL)
    stored = read_status(service, space_id)
    assert "model_id" not in stored and stored["component_count"] == 3


def test_put_without_a_model_field_changes_nothing(service, client, chosen_model_allowed, space_id):
    seed_space(service, space_id, model_id=CHOSEN_MODEL)

    response = client.put(settings_url(space_id), json={})

    assert response.json()["model_id"] == CHOSEN_MODEL
    assert entries_for(service.kb_manager.s3_client, space_id) == []


def test_put_unknown_model_is_400_and_nothing_is_saved(
    service, client, chosen_model_allowed, space_id
):
    seed_space(service, space_id)

    response = client.put(settings_url(space_id), json={"model_id": REFUSED_MODEL})

    assert response.status_code == 400
    assert (
        response.json()["detail"] == f"Model '{REFUSED_MODEL}' is not allowed in this deployment."
    )
    assert "model_id" not in read_status(service, space_id)
    assert entries_for(service.kb_manager.s3_client, space_id) == []
    assert service.space_lock.peek(space_id) is None


def test_put_model_requires_write(service, gated_client, chosen_model_allowed, space_id):
    seed_space(service, space_id)

    with (
        patch("src.api.gates.current_auth_context"),
        patch("src.api.gates.repo_access.can_write", side_effect=WriteDenied()),
    ):
        response = gated_client.put(settings_url(space_id), json={"model_id": CHOSEN_MODEL})

    assert response.status_code == 403
    assert "model_id" not in read_status(service, space_id)
    entries = entries_for(service.kb_manager.s3_client, space_id)
    assert [(e["action"], e["outcome"]) for e in entries] == [(SETTINGS_ACTION, "denied")]


def test_put_model_is_audited_with_the_new_and_the_previous_model(
    service, client, chosen_model_allowed, space_id
):
    seed_space(service, space_id)

    client.put(settings_url(space_id), json={"model_id": CHOSEN_MODEL})
    client.put(settings_url(space_id), json={"model_id": None})

    entries = entries_for(service.kb_manager.s3_client, space_id)
    assert [(e["action"], e["outcome"]) for e in entries] == [
        (SETTINGS_ACTION, "allowed"),
        (SETTINGS_ACTION, "succeeded"),
        (SETTINGS_ACTION, "allowed"),
        (SETTINGS_ACTION, "succeeded"),
    ]
    assert entries[0]["detail"] == {"model_id": CHOSEN_MODEL, "previous": None}
    assert entries[2]["detail"] == {"model_id": None, "previous": CHOSEN_MODEL}


def test_put_model_on_a_busy_space_is_409_space_busy(
    service, client, chosen_model_allowed, space_id
):
    seed_space(service, space_id)
    holder = service.space_lock.acquire(space_id, "refresh")

    response = client.put(settings_url(space_id), json={"model_id": CHOSEN_MODEL})

    service.space_lock.release(holder)
    assert (response.status_code, response.json()["reason"]) == (409, "space_busy")
    assert "model_id" not in read_status(service, space_id)


def test_put_model_of_an_unknown_space_is_404(client, chosen_model_allowed, space_id):
    response = client.put(settings_url(space_id), json={"model_id": CHOSEN_MODEL})

    assert response.status_code == 404


def test_the_overview_of_a_space_uses_its_model(service, chosen_model_allowed, space_id):
    seed_space(service, space_id, model_id=CHOSEN_MODEL)
    generators = []

    class RecordingGenerator:
        def __init__(self, **options):
            generators.append(options)

        def generate_all(self):
            raise RuntimeError("stop after construction")

    with patch("src.vector.space_overview_generator.SpaceOverviewGenerator", RecordingGenerator):
        service.space_overviews._run_space_overview(space_id)

    assert [options["model_override"] for options in generators] == [CHOSEN_MODEL]


def model_ids_of_summaries(mock_bedrock_runtime, calls_before: int) -> set[str]:
    calls = mock_bedrock_runtime.invoke_model.call_args_list[calls_before:]
    return {call.kwargs["modelId"] for call in calls if "titan" not in call.kwargs["modelId"]}


def test_the_next_refresh_summarizes_with_the_space_model(
    service,
    client,
    git_remote,
    chosen_model_allowed,
    isolated_vector_store,
    mock_s3vectors,
    mock_bedrock_runtime,
    caplog,
):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    assert client.put(settings_url(space_id), json={"model_id": CHOSEN_MODEL}).status_code == 200
    git_remote.commit(TREE_V2_CHANGES, "modify, add and remove one file")
    prior_status = open_refresh_run(service, space_id)
    calls_before = len(mock_bedrock_runtime.invoke_model.call_args_list)

    run = run_refresh(service, space_id, prior_status, mock_s3vectors, caplog)

    assert run.result.final_error_step is None
    assert model_ids_of_summaries(mock_bedrock_runtime, calls_before) == {CHOSEN_MODEL}


def test_a_refresh_refuses_a_stored_model_that_is_no_longer_allowed(
    service,
    git_remote,
    chosen_model_allowed,
    isolated_vector_store,
    mock_s3vectors,
    caplog,
):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    write_status(service, space_id, {**read_status(service, space_id), "model_id": REFUSED_MODEL})
    git_remote.commit(TREE_V2_CHANGES, "modify, add and remove one file")
    prior_status = open_refresh_run(service, space_id)

    run = run_refresh(service, space_id, prior_status, mock_s3vectors, caplog)

    assert run.result.final_error_step is not None
    assert f"[settings] model '{REFUSED_MODEL}' is no longer allowed" in read_status(
        service, space_id
    ).get("error", "")
