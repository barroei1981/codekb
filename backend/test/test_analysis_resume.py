"""First-analysis resume (LLD-62): what an uninterrupted analysis leaves behind, and how an interrupted one continues."""

import io
import logging
import subprocess
import tarfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from src.analysis.errors import LockLost, RunStopped
from src.core.token_usage import TokenUsage
from src.persistence.conditional_store import ConditionalStoreError
from src.service.analysis_resume import AnalysisCheckpointRecorder
from src.service.codekb_service import CodeKBService
from src.service.source_archive import extract_source_archive
from test import codekb_service_characterization_support as support
from test.characterization import build_fixture_repo, pinnable_key, zip_fixture_repo
from test.codekb_service_characterization_support import (
    BUCKET,
    FIXTURE_FILES,
    GIT_URL,
    assert_case,
    commit_placeholders,
    upload_zip_space,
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
    return sorted(
        pinnable_key(entry["Key"]) for page in pages for entry in page.get("Contents", [])
    )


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


def write_tarball(path: Path, members: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as archive:
        for name, content in members.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))


class TestExtractSourceArchive:
    def test_extracts_the_tree_and_returns_the_size_of_its_files(self, tmp_path):
        archive = tmp_path / "source.tar.gz"
        write_tarball(archive, {"src/main.py": b"print(1)\n", "README.md": b"hello"})
        destination = tmp_path / "tree"
        destination.mkdir()

        extracted_bytes = extract_source_archive(archive, destination)

        assert extracted_bytes == len(b"print(1)\n") + len(b"hello")
        assert (destination / "src" / "main.py").read_bytes() == b"print(1)\n"

    def test_refuses_a_member_that_escapes_the_destination(self, tmp_path):
        archive = tmp_path / "source.tar.gz"
        write_tarball(archive, {"../escaped.txt": b"outside"})
        destination = tmp_path / "tree"
        destination.mkdir()

        with pytest.raises(tarfile.FilterError):
            extract_source_archive(archive, destination)

        assert not (tmp_path / "escaped.txt").exists()


CHECKPOINT_KEY = "spaces/{space_id}/analysis-checkpoint.json"
SUMMARIZE_RECORDS = "spaces/{space_id}/runs/{run_id}/summarize/"
RUN_ID = "interrupted-run"


class InterruptingControl:
    """Stands in for RunControl: ends the run at a safe point as a stop or as a lost lease."""

    def __init__(self, *, stop_at: str | None = None, lose_lease_at: str | None = None) -> None:
        self.stop_at = stop_at
        self.lose_lease_at = lose_lease_at
        self.lease = SimpleNamespace(record=SimpleNamespace(run_id=RUN_ID))
        self.checkpoint_marks = 0

    def mark_checkpoint(self) -> None:
        self.checkpoint_marks += 1

    def checkpoint(self, safe_point: str) -> None:
        if safe_point == self.stop_at:
            raise RunStopped(safe_point)
        if safe_point == self.lose_lease_at:
            raise LockLost(f"lease lost before '{safe_point}'")


@contextmanager
def killed_process():
    """Within the block no run clears its checkpoint, as when the process dies before its cleanup."""
    with patch.object(AnalysisCheckpointRecorder, "discard"):
        yield


def run_git_pipeline(service, space_id, control, *, summarize=False, analysis_language=None):
    status = {
        "space_id": space_id,
        "status": "ANALYZING",
        "git_url": GIT_URL,
        "branch": "main",
        "created_by_sub": "actor-sub-1",
    }
    if analysis_language:
        status["analysis_language"] = analysis_language
    service._write_status(space_id, status)
    source_dir = service._analysis_work_path(space_id)
    service._run_pipeline(
        space_id,
        source_dir,
        summarize,
        False,
        lambda: service._acquire_source_git(space_id, source_dir, GIT_URL, "main"),
        control=control,
    )


def read_checkpoint(service, space_id) -> dict[str, Any] | None:
    stored = service.space_lock.store.read_json(CHECKPOINT_KEY.format(space_id=space_id))
    return stored[0] if stored else None


def read_summarize_records(service, space_id) -> list[dict[str, Any]]:
    store = service.space_lock.store
    prefix = SUMMARIZE_RECORDS.format(space_id=space_id, run_id=RUN_ID)
    return [store.read_json(key)[0] for key in store.list_keys(prefix)]


def head_commit(repository: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(repository), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def head_source_etag(service, space_id) -> str:
    return service.kb_manager.s3_client.head_object(
        Bucket=BUCKET, Key=f"spaces/{space_id}/source.tar.gz"
    )["ETag"]


def count_model_calls(mock_bedrock_runtime) -> int:
    return sum(
        1
        for call in mock_bedrock_runtime.invoke_model.call_args_list
        if "titan" not in call.kwargs["modelId"]
    )


def test_checkpoint_after_acquire_names_the_commit_and_the_stored_archive(service, git_remote):
    control = InterruptingControl(stop_at="acquire_source")
    with killed_process():
        run_git_pipeline(service, "rec-acquire", control, summarize=True, analysis_language="ja")

    checkpoint = read_checkpoint(service, "rec-acquire")
    assert checkpoint["kind"] == "analysis"
    assert checkpoint["run_id"] == RUN_ID
    assert checkpoint["source_kind"] == "git"
    assert checkpoint["branch_requested"] == "main"
    assert checkpoint["actor_sub"] == "actor-sub-1"
    assert checkpoint["run_parameters"] == {
        "summarize": True,
        "omit_low_business_relevance": False,
        "analysis_language": "ja",
    }
    assert checkpoint["completed_phases"] == ["acquire"]
    assert checkpoint["acquire"] == {
        "git_commit_hash": head_commit(git_remote),
        "branch": "main",
        "source_archive_etag": head_source_etag(service, "rec-acquire"),
    }
    assert control.checkpoint_marks == 1


def test_the_checkpoint_is_written_before_the_source_is_acquired(service, git_remote):
    seen_during_acquire: list[dict[str, Any] | None] = []
    real_acquire = service._acquire_source_git

    def acquire_and_look(*arguments, **keywords):
        seen_during_acquire.append(read_checkpoint(service, "rec-start"))
        return real_acquire(*arguments, **keywords)

    with killed_process(), patch.object(service, "_acquire_source_git", acquire_and_look):
        run_git_pipeline(service, "rec-start", InterruptingControl(stop_at="acquire_source"))

    assert seen_during_acquire[0]["completed_phases"] == []
    assert seen_during_acquire[0]["acquire"] is None


def test_an_upload_checkpoint_records_neither_branch_nor_identity(service, mock_s3, tmp_path):
    upload = service.generate_upload_url("rec-upload")
    repository = build_fixture_repo(tmp_path / "upload-source", FIXTURE_FILES)
    archive = zip_fixture_repo(repository, tmp_path / "source.zip")
    mock_s3.put_object(Bucket=BUCKET, Key=upload["s3_key"], Body=archive.read_bytes())
    space_id = upload["space_id"]
    service._write_status(
        space_id,
        {
            "space_id": space_id,
            "status": "ANALYZING",
            "source_type": "upload",
            "created_by_sub": "s",
        },
    )
    source_dir = service._analysis_work_path(space_id)

    with killed_process():
        service._run_pipeline(
            space_id,
            source_dir,
            False,
            False,
            lambda: service._acquire_source_upload(space_id, source_dir, "rec-upload"),
            control=InterruptingControl(stop_at="acquire_source"),
        )

    checkpoint = read_checkpoint(service, space_id)
    assert (checkpoint["source_kind"], checkpoint["branch_requested"], checkpoint["actor_sub"]) == (
        "upload",
        None,
        None,
    )
    assert checkpoint["acquire"]["git_commit_hash"] is None
    assert checkpoint["acquire"]["source_archive_etag"] == head_source_etag(service, space_id)


def test_the_phases_are_recorded_in_the_order_they_complete(service, git_remote):
    real_analyze = service.orchestrator.analyze_space

    def analyze_reporting_business_context(directory, space_id, **keywords):
        keywords["on_business_context_status"]("in_progress", None)
        keywords["on_business_context_status"]("completed", {"domain": "billing"})
        return real_analyze(directory, space_id, **keywords)

    with (
        killed_process(),
        patch.object(service.orchestrator, "analyze_space", analyze_reporting_business_context),
    ):
        run_git_pipeline(service, "rec-phases", InterruptingControl(stop_at="finalize"))

    assert read_checkpoint(service, "rec-phases")["completed_phases"] == [
        "acquire",
        "business_context",
        "analyze",
    ]


def test_analyze_is_not_recorded_when_the_run_stops_before_its_status_is_written(
    service, git_remote
):
    with killed_process():
        run_git_pipeline(service, "rec-analyze-stop", InterruptingControl(stop_at="analyze"))

    assert read_checkpoint(service, "rec-analyze-stop")["completed_phases"] == ["acquire"]


def test_each_stored_description_is_recorded_once_with_the_usage_spent(
    service, git_remote, isolated_vector_store, mock_bedrock_runtime
):
    model_calls_before = count_model_calls(mock_bedrock_runtime)
    with killed_process():
        run_git_pipeline(
            service, "rec-batches", InterruptingControl(stop_at="finalize"), summarize=True
        )
    model_calls = count_model_calls(mock_bedrock_runtime) - model_calls_before

    records = read_summarize_records(service, "rec-batches")
    recorded_ids = [component_id for record in records for component_id in record["component_ids"]]
    assert sorted(recorded_ids) == sorted(describe_vectors(isolated_vector_store, "rec-batches"))
    assert len(recorded_ids) == len(set(recorded_ids))
    usage = TokenUsage()
    for record in records:
        usage.merge(TokenUsage.from_dict(record["token_usage"]))
    assert usage.totals() == {
        "input": 10 * model_calls,
        "output": 5 * model_calls,
        "total": 15 * model_calls,
    }


@pytest.mark.parametrize(
    "interruption",
    [
        {"stop_at": "acquire_source"},
        {"stop_at": "analyze"},
        {"stop_at": "finalize"},
    ],
)
def test_a_stopped_run_clears_its_checkpoint_and_records(service, git_remote, interruption):
    space_id = f"rec-stopped-{interruption['stop_at'].replace('_', '-')}"

    run_git_pipeline(service, space_id, InterruptingControl(**interruption), summarize=True)

    assert service.get_analysis_status(space_id)["status"] == "FAILED"
    assert [
        key for key in list_space_keys(service, space_id) if "checkpoint" in key or "/runs/" in key
    ] == []


def test_a_failed_acquisition_clears_its_checkpoint(service, git_remote):
    with patch.object(service, "_acquire_source_git", return_value=None):
        service._write_status("rec-no-source", {"space_id": "rec-no-source", "status": "ANALYZING"})
        service._run_pipeline(
            "rec-no-source",
            service._analysis_work_path("rec-no-source"),
            False,
            False,
            lambda: None,
            control=InterruptingControl(),
        )

    assert read_checkpoint(service, "rec-no-source") is None


def test_a_run_that_lost_its_lease_leaves_the_checkpoint_to_the_replica_that_took_over(
    service, git_remote
):
    run_git_pipeline(service, "rec-lost", InterruptingControl(lose_lease_at="analyze"))

    checkpoint = read_checkpoint(service, "rec-lost")
    assert checkpoint["completed_phases"] == ["acquire"]


def test_checkpoint_write_failure_does_not_fail_run(service, git_remote, caplog):
    real_put = service.space_lock.store.put_json

    def refuse_checkpoint_writes(key, body):
        if "checkpoint" in key or "/runs/" in key:
            raise ConditionalStoreError(f"write of {key} failed")
        real_put(key, body)

    with (
        patch.object(service.space_lock.store, "put_json", refuse_checkpoint_writes),
        caplog.at_level(logging.WARNING),
    ):
        run_git_pipeline(service, "rec-write-failure", InterruptingControl(), summarize=True)

    assert service.get_analysis_status("rec-write-failure")["status"] == "READY"
    assert "analysis.checkpoint.write_failed" in caplog.text


def test_a_run_without_a_lease_records_nothing(service, git_remote):
    run_git_pipeline(service, "rec-no-control", None, summarize=True)

    assert service.get_analysis_status("rec-no-control")["status"] == "READY"
    assert read_checkpoint(service, "rec-no-control") is None


def test_an_upload_analysis_through_the_service_leaves_no_checkpoint_behind(
    service, mock_s3, tmp_path
):
    upload, _, final_status = upload_zip_space(service, mock_s3, tmp_path, summarize=True)

    assert final_status["status"] == "READY"
    assert [
        key for key in list_space_keys(service, upload["space_id"]) if "checkpoint" in key
    ] == []
