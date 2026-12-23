"""A refresh at the already-indexed commit ends READY after the clone (L4)."""

import json
from unittest.mock import MagicMock

import pytest

from src.analysis.errors import GitCommandError, RefreshFailed
from src.analysis.refresh_orchestrator import RefreshOrchestrator
from src.flow.flow_analyzer import CALL_GRAPH_VERSION
from test import refresh_characterization_support as support

LANGUAGE_SET_FIELD = RefreshOrchestrator.LANGUAGE_SET_FIELD


def _orchestrator(tmp_path, monkeypatch, **prior_status):
    monkeypatch.setattr("src.service.codekb_service.validate_git_url", lambda url: url)
    orch = RefreshOrchestrator(
        space_id="space",
        prior_status={
            "git_url": "https://github.com/o/r.git",
            "git_commit_hash": "abc",
            LANGUAGE_SET_FIELD: ["python"],
            "call_graph_version": CALL_GRAPH_VERSION,
            **prior_status,
        },
        kb_manager=MagicMock(),
        vectors_client=MagicMock(),
        codekb_service=MagicMock(),
        git_ops=MagicMock(),
    )
    clone = tmp_path / "clone"
    clone.mkdir()
    (clone / "app.py").write_text("def a():\n    return 1\n")
    orch.codekb_service.source_provider.work_path.return_value = clone
    orch._compute_current_language_set = lambda: ["python"]
    return orch


def _stop_at_parse(orch):
    def stop():
        raise RefreshFailed(step="parse_changed", reason="stop", detail="")

    orch._step_parse_changed = stop


@pytest.fixture
def orchestrator(tmp_path, monkeypatch):
    return _orchestrator(tmp_path, monkeypatch)


def test_same_commit_skips_everything_after_the_clone(orchestrator):
    orchestrator.git_ops.clone_shallow.return_value = "abc"

    result = orchestrator.run()

    assert result.final_error_step is None
    orchestrator.git_ops.fetch_specific_sha.assert_not_called()
    orchestrator.kb_manager.import_knowledge_base.assert_not_called()
    orchestrator.kb_manager._write_staging_kb.assert_not_called()
    last = orchestrator.codekb_service._update_pipeline_status.call_args
    assert last.args[:4] == ("space", "READY", "unchanged", "completed")
    assert last.kwargs["refresh_run"] is True
    # Zeros replace the previous refresh's summary.
    summary = last.kwargs["extra"]["refresh_result"]
    assert (summary["files_added"], summary["files_modified"], summary["vectors_upserted"]) == (0, 0, 0)


def test_a_new_commit_goes_on_to_fetch_the_prior_one(orchestrator):
    orchestrator.git_ops.clone_shallow.return_value = "def"
    # Stop the run at the diff; only the fetch before it matters here.
    orchestrator.git_ops.diff_name_status.side_effect = GitCommandError("git diff", 128, "stop")

    orchestrator.run()

    orchestrator.git_ops.fetch_specific_sha.assert_called_once()


def test_same_commit_with_a_new_grammar_indexes_its_files(tmp_path, monkeypatch):
    orch = _orchestrator(tmp_path, monkeypatch)
    orch._compute_current_language_set = lambda: ["dart", "python"]

    def clone(*args, **kwargs):
        (tmp_path / "clone" / "lib").mkdir(parents=True)
        (tmp_path / "clone" / "lib" / "main.dart").write_text("void main() {}\n")
        return "abc"

    orch.git_ops.clone_shallow.side_effect = clone
    _stop_at_parse(orch)

    result = orch.run()

    assert result.final_error_step == "parse_changed"
    assert orch._injected_added_paths == frozenset({"lib/main.dart"})
    orch.git_ops.fetch_specific_sha.assert_not_called()


def test_same_commit_after_a_failed_refresh_runs_in_full(tmp_path, monkeypatch):
    orch = _orchestrator(tmp_path, monkeypatch, status="REFRESH_FAILED")
    orch.git_ops.clone_shallow.return_value = "abc"
    _stop_at_parse(orch)

    result = orch.run()

    assert result.final_error_step == "parse_changed"


def test_same_commit_with_an_older_call_graph_goes_on_to_rebuild_it(tmp_path, monkeypatch):
    orch = _orchestrator(tmp_path, monkeypatch, call_graph_version=None)
    orch.git_ops.clone_shallow.return_value = "abc"
    _stop_at_parse(orch)

    result = orch.run()

    assert result.final_error_step == "parse_changed"


isolated_vector_store = pytest.fixture(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(support.discard_source_cache_entries_created_by_the_test)
describing_bedrock = pytest.fixture(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)


@pytest.mark.usefixtures("isolated_vector_store", "source_cache_cleanup", "describing_bedrock")
def test_rebuilding_an_older_call_graph_calls_no_model(
    service, git_remote, mock_s3vectors, mock_bedrock_runtime, caplog
):
    git_remote.commit({"app.py": "def a():\n    return b()\n\ndef b():\n    return 1\n"}, "v1")
    space_id = service.start_analysis(
        support.GIT_URL,
        branch="main",
        summarize=True,
        omit_low_business_relevance=True,
        visibility="public",
    )["space_id"]
    support.wait_for_ready(service, space_id)
    assert support.read_status(service, space_id)["call_graph_version"] == CALL_GRAPH_VERSION
    stored = json.loads(support.read_space_object(service, space_id, "knowledge_base.json"))
    current_graph = stored["call_graph"]
    assert any(current_graph.values())
    stored["call_graph"] = {caller: [] for caller in current_graph}
    # Scoring again would replace these; a function it promoted would stay undescribed.
    for component in stored["components"]:
        component["business_behavior"]["business_relevance_reasons"] = ["as first scored"]
    service.kb_manager.s3_client.put_object(
        Bucket=support.BUCKET,
        Key=f"spaces/{space_id}/knowledge_base.json",
        Body=json.dumps(stored),
    )
    status = support.read_status(service, space_id)
    del status["call_graph_version"]
    support.write_status(service, space_id, status)
    prior_status = support.open_refresh_run(service, space_id)
    mock_bedrock_runtime.invoke_model.reset_mock()

    run = support.run_refresh(service, space_id, prior_status, mock_s3vectors, caplog)

    assert run.result.final_error_step is None
    mock_bedrock_runtime.invoke_model.assert_not_called()
    rebuilt = json.loads(support.read_space_object(service, space_id, "knowledge_base.json"))
    assert rebuilt["call_graph"] == current_graph
    # Not scored again: a function scoring promoted would stay undescribed.
    assert all(
        component["business_behavior"]["business_relevance_reasons"] == ["as first scored"]
        for component in rebuilt["components"]
    )
    assert support.read_status(service, space_id)["call_graph_version"] == CALL_GRAPH_VERSION
