"""First-analysis resume (LLD-62): what an uninterrupted analysis leaves behind, and how an interrupted one continues."""

from typing import Any

import pytest

from src.service.codekb_service import CodeKBService
from test import codekb_service_characterization_support as support
from test.codekb_service_characterization_support import (
    BUCKET,
    GIT_URL,
    assert_case,
    commit_placeholders,
    wait_for_terminal_status,
)

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)


def list_space_keys(service: CodeKBService, space_id: str) -> list[str]:
    pages = service.kb_manager.s3_client.get_paginator("list_objects_v2").paginate(
        Bucket=BUCKET, Prefix=f"spaces/{space_id}/"
    )
    return sorted(entry["Key"] for page in pages for entry in page.get("Contents", []))


def describe_vectors(vectors_store: dict[str, Any], space_id: str) -> dict[str, str]:
    return {
        key: entry["metadata"].get("description", "")
        for key, entry in sorted(vectors_store.items())
        if key.startswith(f"{space_id}::")
    }


def test_uninterrupted_analysis_object_set_unchanged(service, git_remote, isolated_vector_store):
    started = service.start_analysis(GIT_URL, branch="main", visibility="public", summarize=True)
    space_id = started["space_id"]
    final_status = wait_for_terminal_status(service, space_id)

    assert final_status["status"] == "READY", final_status
    assert_case(
        "analysis_resume_uninterrupted",
        "CodeKBService.start_analysis(summarize=True)+get_analysis_status",
        {
            "final_status": final_status,
            "space_keys": list_space_keys(service, space_id),
            "vectors": describe_vectors(isolated_vector_store, space_id),
        },
        {space_id: "<space-id>", **commit_placeholders(git_remote)},
    )
