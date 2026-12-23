"""Space history points (FR-31, LLD-61): one write-once point per successful run."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.models import KnowledgeBase
from src.persistence.conditional_store import ConditionalStoreError
from src.service.space_history import SpaceHistory
from test import refresh_characterization_support as support
from test.refresh_characterization_support import (
    BUCKET,
    TREE_V1,
    TREE_V2_CHANGES,
    create_space_at,
    open_refresh_run,
    run_refresh,
)

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)

TREE_V3_CHANGES = {
    "core/tax.py": (
        "def add_tax(price, rate=0.25):\n"
        '    """Return the price with a higher sales tax added."""\n'
        "    return price + price * rate\n"
    ),
}
FIXED_TIME = datetime(2026, 3, 4, 5, 6, 7, 891011, tzinfo=timezone.utc)


def history_keys(service, space_id):
    listing = service.kb_manager.s3_client.list_objects_v2(
        Bucket=BUCKET, Prefix=f"spaces/{space_id}/history/"
    )
    return [entry["Key"] for entry in listing.get("Contents", [])]


def refresh_to_new_commit(service, git_remote, space_id, tree, message, mock_s3vectors, caplog):
    commit = git_remote.commit(tree, message)
    prior_status = open_refresh_run(service, space_id)
    run = run_refresh(service, space_id, prior_status, mock_s3vectors, caplog)
    assert run.result.final_error_step is None
    return commit


def test_two_refreshes_give_two_points_in_time_order(service, git_remote, mock_s3vectors, caplog):
    first_commit = git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    second_commit = refresh_to_new_commit(
        service, git_remote, space_id, TREE_V2_CHANGES, "second", mock_s3vectors, caplog
    )
    third_commit = refresh_to_new_commit(
        service, git_remote, space_id, TREE_V3_CHANGES, "third", mock_s3vectors, caplog
    )

    points = service.history.points(space_id, limit=10)

    assert [point["run_kind"] for point in points] == ["analysis", "refresh", "refresh"]
    assert [point["commit"] for point in points] == [first_commit, second_commit, third_commit]
    times = [datetime.fromisoformat(point["time"]) for point in points]
    assert times == sorted(times) and len(set(times)) == 3
    assert all(moment.tzinfo is not None for moment in times)


def test_point_records_the_counts_of_the_committed_knowledge_base(service, git_remote):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    status = service.read_status(space_id)
    knowledge_base = service.get_knowledge_base_raw(space_id)

    [point] = service.history.points(space_id, limit=10)

    assert sum(point["components_by_type"].values()) == status["component_count"]
    assert sum(point["components_by_language"].values()) == len(knowledge_base["components"])
    assert set(point["components_by_language"]) == set(status["languages"])
    assert point["files"] == len(TREE_V1)
    assert point["lines"] == status["statistics"]["total_lines"]
    assert point["call_graph_entries"] == status["statistics"]["call_graph_entries"]
    assert set(point) == {
        "time",
        "commit",
        "components_by_type",
        "components_by_language",
        "files",
        "lines",
        "call_graph_entries",
        "run_kind",
    }


def test_failed_and_unchanged_refresh_add_no_point(service, git_remote, mock_s3vectors, caplog):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    assert len(history_keys(service, space_id)) == 1

    unchanged_status = open_refresh_run(service, space_id)
    run_refresh(service, space_id, unchanged_status, mock_s3vectors, caplog)
    assert len(history_keys(service, space_id)) == 1

    git_remote.commit(TREE_V2_CHANGES, "second")
    failing_status = open_refresh_run(service, space_id)
    with patch.object(
        service.kb_manager, "_write_staging_kb", side_effect=OSError("staging write refused")
    ):
        run = run_refresh(service, space_id, failing_status, mock_s3vectors, caplog)
    assert run.result.final_error_step == "stage_kb"
    assert len(history_keys(service, space_id)) == 1


def test_append_is_write_once(service, git_remote, caplog):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    knowledge_base = service.kb_manager.import_knowledge_base(space_id)
    history = SpaceHistory(service.kb_manager, clock=lambda: FIXED_TIME)

    history.append(space_id, "refresh", "a" * 32, knowledge_base, {"total_lines": 5}, "abc")
    history.append(space_id, "refresh", "a" * 32, knowledge_base, {"total_lines": 99}, "def")

    key = f"spaces/{space_id}/history/20260304T050607Z-{'a' * 32}.json"
    assert key in history_keys(service, space_id)
    body = json.loads(
        service.kb_manager.s3_client.get_object(Bucket=BUCKET, Key=key)["Body"].read()
    )
    assert (body["commit"], body["lines"], body["schema_version"]) == ("abc", 5, 1)
    assert body["time"] == FIXED_TIME.isoformat()
    assert body["run_id"] == "a" * 32
    assert "history point already written" in caplog.text


def test_failed_write_is_logged_and_does_not_raise(service, git_remote, caplog):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    knowledge_base = service.kb_manager.import_knowledge_base(space_id)
    history = SpaceHistory(service.kb_manager)

    with patch(
        "src.service.space_history.ConditionalObjectStore.create_json",
        side_effect=ConditionalStoreError("bucket unreachable"),
    ):
        history.append(space_id, "analysis", "b" * 32, knowledge_base, {}, None)

    assert "history point not written" in caplog.text
    assert len(history_keys(service, space_id)) == 1


def test_points_keeps_the_newest_and_skips_unreadable_points(service, git_remote, caplog):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    knowledge_base = service.kb_manager.import_knowledge_base(space_id)
    for day in (1, 2, 3):
        moment = datetime(2027, 1, day, tzinfo=timezone.utc)
        SpaceHistory(service.kb_manager, clock=lambda moment=moment: moment).append(
            space_id, "refresh", f"{day:032d}", knowledge_base, {}, None
        )
    service.kb_manager.s3_client.put_object(
        Bucket=BUCKET, Key=f"spaces/{space_id}/history/20270102T000000Z-broken.json", Body=b"{"
    )

    points = service.history.points(space_id, limit=3)

    assert [point["time"][:10] for point in points] == ["2027-01-02", "2027-01-03"]
    assert "history point skipped" in caplog.text


def test_points_of_a_space_without_history_is_empty(service):
    assert service.history.points("never-analysed", limit=10) == []


def finalize_analysis(service, space_id, pipeline_steps, source_metadata):
    knowledge_base = KnowledgeBase(space_id=space_id, source_directory="/tmp/upload")
    service._write_status(
        space_id, {"space_id": space_id, "status": "ANALYZING", "pipeline_steps": pipeline_steps}
    )
    context = SimpleNamespace(
        knowledge_base=knowledge_base,
        statistics={"total_lines": 7, "call_graph_entries": 3},
        ignore_status={},
    )
    service._finalize_pipeline(space_id, context, False, None, source_metadata)


def test_failed_analysis_adds_no_point(service):
    finalize_analysis(service, "failed-analysis", [{"step": "analyze", "status": "failed"}], {})

    assert service.read_status("failed-analysis")["status"] == "FAILED"
    assert history_keys(service, "failed-analysis") == []


def test_upload_analysis_point_has_no_commit(service):
    finalize_analysis(service, "uploaded-space", [], {})

    [point] = service.history.points("uploaded-space", limit=10)

    assert point["commit"] is None
    assert (point["run_kind"], point["lines"], point["call_graph_entries"]) == ("analysis", 7, 3)
    assert point["components_by_type"] == {}
