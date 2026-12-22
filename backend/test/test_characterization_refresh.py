"""Characterization of RefreshOrchestrator.run() (IFACE-19): a full and an incremental refresh.

Each case indexes a fixture repository through ``CodeKBService``, advances the fake remote, runs
``RefreshOrchestrator(...).run()`` and compares what it returned, how the status moved, what
reached S3 and the vector index, and which ``refresh.*`` events were logged with a golden under
``fixtures/characterization/refresh/``. The goldens are the contract the planned split of the
orchestrator module must keep, so nothing here patches a name inside
``src.analysis.refresh_orchestrator``: only ``socket.getaddrinfo``, ``subprocess.run``, the Bedrock
fakes and the in-memory vector store are replaced.
"""

from unittest.mock import patch

import pytest

from test import refresh_characterization_support as support
from test.refresh_characterization_support import (
    STALE_TREE,
    TREE_V1,
    TREE_V2_CHANGES,
    assert_refresh_case,
    commit_placeholders,
    create_space_at,
    open_refresh_run,
    read_space_object,
    run_refresh,
)

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)


def test_full_refresh_matches_golden(
    service, git_remote, isolated_vector_store, mock_s3vectors, caplog
):
    git_remote.commit(STALE_TREE, "stale only")
    space_id = create_space_at(service)
    git_remote.commit({**TREE_V1, "core/stale.py": None}, "first real version")
    prior_status = open_refresh_run(service, space_id)

    run = run_refresh(service, space_id, prior_status, mock_s3vectors, caplog)

    assert run.result.final_error_step is None
    assert_refresh_case(
        "full_refresh",
        service,
        space_id,
        run,
        isolated_vector_store,
        {space_id: "<space-id>", **commit_placeholders(git_remote)},
    )


def test_incremental_refresh_matches_golden(
    service, git_remote, isolated_vector_store, mock_s3vectors, caplog
):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    git_remote.commit(TREE_V2_CHANGES, "modify, add and remove one file")
    prior_status = open_refresh_run(service, space_id)

    run = run_refresh(service, space_id, prior_status, mock_s3vectors, caplog)

    assert run.result.final_error_step is None
    assert_refresh_case(
        "incremental_refresh",
        service,
        space_id,
        run,
        isolated_vector_store,
        {space_id: "<space-id>", **commit_placeholders(git_remote)},
    )


def test_unchanged_commit_finishes_unchanged(
    service, git_remote, isolated_vector_store, mock_s3vectors, caplog
):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    prior_status = open_refresh_run(service, space_id)

    run = run_refresh(service, space_id, prior_status, mock_s3vectors, caplog)

    assert run.result.final_error_step is None
    assert run.vectors_written == []
    assert_refresh_case(
        "unchanged_commit",
        service,
        space_id,
        run,
        isolated_vector_store,
        {space_id: "<space-id>", **commit_placeholders(git_remote)},
    )


def test_failure_at_stage_kb_leaves_the_canonical_kb(
    service, git_remote, isolated_vector_store, mock_s3vectors, caplog
):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    git_remote.commit(TREE_V2_CHANGES, "modify, add and remove one file")
    prior_status = open_refresh_run(service, space_id)
    canonical_before = read_space_object(service, space_id, "knowledge_base.json")

    with patch.object(
        service.kb_manager, "_write_staging_kb", side_effect=OSError("staging write refused")
    ):
        run = run_refresh(service, space_id, prior_status, mock_s3vectors, caplog)

    assert run.result.final_error_step == "stage_kb"
    assert read_space_object(service, space_id, "knowledge_base.json") == canonical_before
    assert_refresh_case(
        "stage_kb_failure",
        service,
        space_id,
        run,
        isolated_vector_store,
        {space_id: "<space-id>", **commit_placeholders(git_remote)},
    )
