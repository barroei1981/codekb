"""Characterization of CodeKBService (IFACE-18): the analysis, refresh and error flows.

Every case drives ``CodeKBService.instance()`` over the moto bucket and compares what came back,
what reached S3 and how the status moved with a golden under
``fixtures/characterization/codekb_service/``. The goldens are the contract the planned split of
the service module must keep, so nothing here patches a name inside ``src.service.codekb_service``:
only ``socket.getaddrinfo``, ``subprocess.run``, the Bedrock fakes and the Strands agent are
replaced, and none of those move with the split.
"""

from typing import Any

import pytest

from src.service.errors import HyperspaceNotFoundError, ServiceError, SpaceNotFoundError
from test import codekb_service_characterization_support as support
from test.config_reload_support import set_env_and_reload_config
from test.codekb_service_characterization_support import (
    GIT_HOST,
    GIT_URL,
    assert_case,
    commit_all,
    commit_placeholders,
    describe_upload_url,
    snapshot_space,
    upload_zip_space,
    wait_for_terminal_status,
)

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
status_recorder = pytest.fixture(support.record_status_transitions)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)
git_space = pytest.fixture(support.create_git_space)


def test_upload_analysis_happy(service, mock_s3, tmp_path, status_recorder):
    upload, started, final_status = upload_zip_space(service, mock_s3, tmp_path, summarize=True)
    space_id = upload["space_id"]

    assert final_status["status"] == "READY"
    assert_case(
        "upload_analysis_happy",
        "CodeKBService.generate_upload_url+start_upload_analysis+get_analysis_status",
        {
            "generate_upload_url": describe_upload_url(upload),
            "start_upload_analysis": started,
            "final_status": final_status,
        },
        {space_id: "<space-id>"},
        s3_objects=snapshot_space(service, space_id, whole_knowledge_base=True),
        transitions=status_recorder.transitions,
    )


def test_git_analysis_happy(git_space, service, git_remote):
    space_id = git_space["started"]["space_id"]
    assert_case(
        "git_analysis_happy",
        "CodeKBService.start_analysis+get_analysis_status",
        {
            "start_analysis": git_space["started"],
            "final_status": service.get_analysis_status(space_id),
            "list_remote_branches": service.list_remote_branches(GIT_URL),
        },
        {space_id: "<space-id>", **commit_placeholders(git_remote)},
        s3_objects=snapshot_space(service, space_id),
        transitions=git_space["transitions"],
    )


def refresh_and_wait(service, space_id) -> tuple[dict[str, Any], dict[str, Any]]:
    result = service.refresh_space(space_id, actor="characterizer")
    return result, wait_for_terminal_status(service, space_id)


def test_refresh_unchanged(git_space, git_remote, service, status_recorder):
    space_id = git_space["started"]["space_id"]
    status_recorder.transitions.clear()

    result, final_status = refresh_and_wait(service, space_id)

    assert final_status["status"] == "READY"
    assert_case(
        "refresh_unchanged",
        "CodeKBService.refresh_space+get_analysis_status",
        {"refresh_space": result, "final_status": final_status},
        {space_id: "<space-id>", **commit_placeholders(git_remote)},
        s3_objects=snapshot_space(service, space_id),
        transitions=status_recorder.transitions,
    )


def test_refresh_one_file_changed(git_space, git_remote, service, status_recorder):
    space_id = git_space["started"]["space_id"]
    python_file = git_remote / "src" / "parser_test_python.py"
    python_file.write_text(
        python_file.read_text() + "\n\ndef added_by_second_commit():\n    return 1\n"
    )
    commit_all(git_remote, "second commit")
    status_recorder.transitions.clear()

    result, final_status = refresh_and_wait(service, space_id)

    assert final_status["status"] == "READY"
    assert_case(
        "refresh_one_file_changed",
        "CodeKBService.refresh_space+get_analysis_status",
        {
            "refresh_space": result,
            "final_status": final_status,
            "functions": sorted(
                component["id"].split("::", 1)[1]
                for component in service.list_components(space_id, "function")
            ),
        },
        {space_id: "<space-id>", **commit_placeholders(git_remote)},
        s3_objects=snapshot_space(service, space_id),
        transitions=status_recorder.transitions,
    )


def describe_error(expected: type[Exception], call, *arguments, **keywords) -> dict[str, Any]:
    with pytest.raises(expected) as raised:
        call(*arguments, **keywords)
    return {
        "type": type(raised.value).__name__,
        "status_code": getattr(raised.value, "status_code", None),
        "message": str(raised.value),
    }


def test_error_cases(service, mock_s3, tmp_path, monkeypatch):
    set_env_and_reload_config(monkeypatch, "CODEKB_ALLOWED_GIT_HOSTS", GIT_HOST)
    upload, _, upload_status = upload_zip_space(service, mock_s3, tmp_path, summarize=False)
    pending = service.generate_upload_url("char-pending")
    disallowed_host = "https://disallowed.example.test/org/repo.git"

    errors = {
        "get_space_missing": describe_error(SpaceNotFoundError, service.get_space, "char-missing"),
        "refresh_space_missing": describe_error(
            SpaceNotFoundError, service.refresh_space, "char-missing"
        ),
        "refresh_space_not_ready": describe_error(
            ServiceError, service.refresh_space, pending["space_id"]
        ),
        "refresh_space_upload_sourced": describe_error(
            ServiceError, service.refresh_space, upload["space_id"]
        ),
        "start_upload_analysis_without_upload": describe_error(
            ServiceError, service.start_upload_analysis, "char-never-uploaded", "never uploaded"
        ),
        "start_analysis_disallowed_host": describe_error(
            ServiceError, service.start_analysis, disallowed_host, visibility="public"
        ),
        "start_analysis_disallowed_scheme": describe_error(
            ServiceError,
            service.start_analysis,
            "ftp://git.example.test/r.git",
            visibility="public",
        ),
        "get_hyperspace_missing": describe_error(
            HyperspaceNotFoundError, service.get_hyperspace, "char-missing"
        ),
        "create_hyperspace_empty": describe_error(
            ServiceError, service.create_hyperspace, "char-empty", []
        ),
    }

    assert upload_status["status"] == "READY"
    assert_case(
        "errors",
        "CodeKBService error paths",
        errors,
        {upload["space_id"]: "<upload-space-id>", pending["space_id"]: "<pending-space-id>"},
    )
