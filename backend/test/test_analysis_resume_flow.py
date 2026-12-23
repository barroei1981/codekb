"""First-analysis resume (LLD-62): an interrupted analysis continues from its last completed phase."""

import json
import logging
import subprocess
import tarfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from src.analysis.run_checkpoint import CheckpointLoader
from src.analysis import git_ops
from src.analysis.errors import GitCommandError
from src.analysis.repo_business_context_extractor import RepoBusinessContextExtractor
from src.analysis.run_checkpoint import CheckpointWriter
from src.core import config
from src.core.config import ConfigurationManager
from src.service.analysis_resume import restore_source
from src.service.codekb_service import CodeKBService
from src.service.errors import PipelineCapacityError
from src.service.pipeline_pool import pipeline_pool
from src.service.run_recovery import mark_runs_interrupted
from test import codekb_service_characterization_support as support
from test.run_recovery_support import sweep_only, wait_for_status
from test.characterization import (
    build_fixture_repo,
    normalise,
    pinnable_key,
    zip_fixture_repo,
)
from test.codekb_service_characterization_support import (
    BUCKET,
    FIXTURE_FILES,
    GIT_URL,
    mask_identifiers,
    wait_for_terminal_status,
)

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)

WAIT_SECONDS = 30
POLL_INTERVAL_SECONDS = 0.05
CHECKPOINT_KEY = "spaces/{space_id}/analysis-checkpoint.json"


class ContainerDied(BaseException):
    """Raised where a killed container would simply stop: nothing after it runs on that replica."""


class DyingControl:
    """Stands in for RunControl and dies at a named safe point, or at its nth summarization one."""

    def __init__(self, lock, lease, *, die_at: str, nth: int = 1) -> None:
        self._lock = lock
        self.lease = lease
        self._die_at = die_at
        self._remaining = nth

    def checkpoint(self, safe_point: str) -> None:
        if safe_point == self._die_at:
            self._remaining -= 1
            if self._remaining == 0:
                raise ContainerDied(safe_point)

    def mark_checkpoint(self) -> None:
        self._lock.mark_checkpoint(self.lease)


@pytest.fixture
def sequential_single_description_batches(monkeypatch):
    """One description per model call and no concurrency, so the batches complete in order."""
    real_require_config = config.require_config
    overrides = {"summarization.batch_size": 1, "summarization.concurrency": 1}
    monkeypatch.setattr(
        config,
        "require_config",
        lambda key, *rest: overrides.get(key, real_require_config(key, *rest)),
    )


def vector_keys(vector_store, space_id) -> list[str]:
    return [key for key in vector_store if key.startswith(f"{space_id}::")]


def model_calls(mock_bedrock_runtime) -> int:
    return sum(
        1
        for call in mock_bedrock_runtime.invoke_model.call_args_list
        if "titan" not in call.kwargs["modelId"]
    )


def vectors_put(mock_s3vectors, since: int) -> list[str]:
    return [
        vector["key"]
        for call in mock_s3vectors.put_vectors.call_args_list[since:]
        for vector in call.kwargs["vectors"]
    ]


def wait_until(condition, description: str) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not condition():
        assert time.monotonic() < deadline, f"never became true: {description}"
        time.sleep(POLL_INTERVAL_SECONDS)


def read_status(service, space_id) -> dict[str, Any]:
    return service._read_status(space_id)


def space_keys(service, space_id) -> list[str]:
    return [pinnable_key(key) for key in service.space_lock.store.list_keys(f"spaces/{space_id}/")]


def outcome_of(service, space_id, vector_store, git_remote) -> dict[str, Any]:
    """The final status, the space's objects and its descriptions, without ids and moments."""
    status = service.get_analysis_status(space_id)
    status.pop("lock", None)
    document = {
        "status": status,
        "keys": space_keys(service, space_id),
        "vectors": {
            key: entry["metadata"].get("description", "")
            for key, entry in sorted(vector_store.items())
            if key.startswith(f"{space_id}::")
        },
    }
    return normalise(
        mask_identifiers(
            document, {space_id: "<space-id>", **support.commit_placeholders(git_remote)}
        )
    )


def start_and_die(service, start, *, die_at: str, nth: int = 1) -> tuple[str, Any]:
    """Run ``start`` with a container that dies at ``die_at``; return the space id and its lease.

    ``die_at`` is a safe point, or "acquire" for a death while the source is being acquired. The
    lock of the dead container is left expired, as it is when nothing renews it.
    """
    real_run_pipeline = service.analysis_pipeline._run_pipeline

    def run_until_death(space_id, source_dir, summarize, omit_low, acquire_source, control=None):
        def die_acquiring():
            raise ContainerDied("acquire")

        dying = DyingControl(service.space_lock, control.lease, die_at=die_at, nth=nth)
        # A killed process runs no clean-up, so the checkpoint it wrote stays.
        with patch.object(CheckpointWriter, "discard"), contextmanager_suppress(ContainerDied):
            real_run_pipeline(
                space_id,
                source_dir,
                summarize,
                omit_low,
                die_acquiring if die_at == "acquire" else acquire_source,
                control=dying,
            )

    with patch.object(service, "_run_pipeline", run_until_death):
        space_id = start()
        wait_until(
            lambda: pipeline_pool().in_use == 0 and service.space_lock.peek(space_id) is None,
            "the dying run has ended",
        )
    lease = service.space_lock.acquire(space_id, "analysis", "dead-container-run")
    service.space_lock.mark_checkpoint(lease)
    service.space_lock.expire(lease)
    return space_id, lease


def create_space_and_die(service, *, die_at: str, nth: int = 1, summarize=True, omit_low=False):
    return start_and_die(
        service,
        lambda: service.start_analysis(
            GIT_URL,
            branch="main",
            visibility="public",
            summarize=summarize,
            omit_low_business_relevance=omit_low,
            actor_sub="sub-1",
        )["space_id"],
        die_at=die_at,
        nth=nth,
    )


def create_upload_space_and_die(service, mock_s3, tmp_path, *, die_at: str):
    upload = service.generate_upload_url("resume-upload")
    repository = build_fixture_repo(tmp_path / "upload-source", FIXTURE_FILES)
    archive = zip_fixture_repo(repository, tmp_path / "source.zip")
    mock_s3.put_object(Bucket=BUCKET, Key=upload["s3_key"], Body=archive.read_bytes())
    return start_and_die(
        service,
        lambda: service.start_upload_analysis(upload["space_id"], "resume-upload", summarize=True)[
            "space_id"
        ],
        die_at=die_at,
    )


@contextmanager
def contextmanager_suppress(*exceptions):
    try:
        yield
    except exceptions:
        pass


def resume_and_wait(service, space_id, lease) -> dict[str, Any]:
    taken = service.space_lock.take_over_expired(space_id, "analysis", lease.record.run_id)
    assert taken is not None
    service.space_runs.resume_analysis(space_id, taken)
    return wait_for_terminal_status(service, space_id)


def uninterrupted_outcome(service, git_remote, vector_store) -> dict[str, Any]:
    started = service.start_analysis(
        GIT_URL, branch="main", visibility="public", summarize=True, actor_sub="sub-1"
    )
    status = wait_for_terminal_status(service, started["space_id"])
    assert status["status"] == "READY", status
    return outcome_of(service, started["space_id"], vector_store, git_remote)


def read_checkpoint(service, space_id) -> dict[str, Any] | None:
    stored = service.space_lock.store.read_json(CHECKPOINT_KEY.format(space_id=space_id))
    return stored[0] if stored else None


def head_commit(repository) -> str:
    return subprocess.run(
        ["git", "-C", str(repository), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit_to_remote(repository, file_name: str) -> None:
    (repository / file_name).write_text("def pushed_while_interrupted():\n    return 1\n")
    support.commit_all(repository, "later")


def delete_source_archive(service, space_id) -> None:
    service.kb_manager.s3_client.delete_object(
        Bucket=BUCKET, Key=f"spaces/{space_id}/source.tar.gz"
    )


def test_resume_after_analyze_skips_parse_and_business_context(
    service, git_remote, isolated_vector_store
):
    expected = uninterrupted_outcome(service, git_remote, isolated_vector_store)
    space_id, lease = create_space_and_die(service, die_at="summarize")
    assert read_checkpoint(service, space_id)["completed_phases"] == ["acquire", "analyze"]

    def must_not_run(*arguments, **keywords):
        raise AssertionError("the analysis was run again")

    with (
        patch.object(service.orchestrator, "analyze_space", must_not_run),
        patch.object(RepoBusinessContextExtractor, "extract", must_not_run),
    ):
        status = resume_and_wait(service, space_id, lease)

    assert status["status"] == "READY", status
    assert outcome_of(service, space_id, isolated_vector_store, git_remote) == expected


def test_resume_reuses_the_business_context_the_model_already_returned(
    service, git_remote, isolated_vector_store
):
    business_context = {"domain": "billing", "error": None}
    with patch.object(RepoBusinessContextExtractor, "extract", return_value=business_context):
        space_id, lease = create_space_and_die(service, die_at="business_context", omit_low=True)
    assert read_checkpoint(service, space_id)["completed_phases"] == ["acquire", "business_context"]

    def must_not_run(*arguments, **keywords):
        raise AssertionError("the model was called for the business context again")

    with patch.object(RepoBusinessContextExtractor, "extract", must_not_run):
        status = resume_and_wait(service, space_id, lease)

    assert status["status"] == "READY", status
    assert status["business_context"] == business_context


def test_resume_during_summarize_calls_model_only_for_unrecorded(
    service,
    git_remote,
    isolated_vector_store,
    sequential_single_description_batches,
    mock_bedrock_runtime,
    mock_s3vectors,
):
    calls_before = model_calls(mock_bedrock_runtime)
    expected = uninterrupted_outcome(service, git_remote, isolated_vector_store)
    calls_of_uninterrupted_run = model_calls(mock_bedrock_runtime) - calls_before

    calls_before = model_calls(mock_bedrock_runtime)
    puts_before = len(mock_s3vectors.put_vectors.call_args_list)
    space_id, lease = create_space_and_die(service, die_at="summarize", nth=4)
    calls_of_first_run = model_calls(mock_bedrock_runtime) - calls_before
    described_by_first_run = vectors_put(mock_s3vectors, puts_before)
    calls_before = model_calls(mock_bedrock_runtime)
    puts_before = len(mock_s3vectors.put_vectors.call_args_list)
    resume_and_wait(service, space_id, lease)

    calls_of_resumed_run = model_calls(mock_bedrock_runtime) - calls_before
    described_by_resumed_run = vectors_put(mock_s3vectors, puts_before)
    assert 0 < calls_of_first_run < calls_of_uninterrupted_run
    assert calls_of_first_run + calls_of_resumed_run == calls_of_uninterrupted_run
    assert set(described_by_first_run) | set(described_by_resumed_run) == set(
        vector_keys(isolated_vector_store, space_id)
    )
    assert outcome_of(service, space_id, isolated_vector_store, git_remote) == expected


def test_resume_uses_recorded_commit_not_new_head(service, git_remote, isolated_vector_store):
    expected = uninterrupted_outcome(service, git_remote, isolated_vector_store)
    recorded_commit = head_commit(git_remote)
    space_id, lease = create_space_and_die(service, die_at="summarize")
    commit_to_remote(git_remote, "later.py")

    with patch("src.analysis.git_ops.run_git", side_effect=AssertionError("git was run")):
        status = resume_and_wait(service, space_id, lease)

    assert status["status"] == "READY", status
    assert status["git_commit_hash"] == recorded_commit != head_commit(git_remote)
    assert outcome_of(service, space_id, isolated_vector_store, git_remote) == expected


def test_resume_fetches_the_recorded_commit_when_the_archive_is_gone(
    service, git_remote, isolated_vector_store
):
    recorded_commit = head_commit(git_remote)
    space_id, lease = create_space_and_die(service, die_at="summarize")
    commit_to_remote(git_remote, "later.py")
    delete_source_archive(service, space_id)

    with patch(
        "src.service.analysis_resume.git_ops.fetch_specific_sha",
        wraps=git_ops.fetch_specific_sha,
    ) as fetch:
        status = resume_and_wait(service, space_id, lease)

    assert status["status"] == "READY", status
    assert fetch.call_args.args[2] == recorded_commit
    assert status["git_commit_hash"] == recorded_commit
    assert f"spaces/{space_id}/source.tar.gz" in space_keys(service, space_id)
    knowledge_base = json.loads(
        service.kb_manager.s3_client.get_object(
            Bucket=BUCKET, Key=f"spaces/{space_id}/knowledge_base.json"
        )["Body"].read()
    )
    assert not [c for c in knowledge_base["components"] if "later" in c["id"]]


def test_unrestorable_source_ends_resume_source_unavailable(
    service, git_remote, isolated_vector_store, mock_bedrock_runtime
):
    space_id, lease = create_space_and_die(service, die_at="summarize")
    delete_source_archive(service, space_id)
    calls_before = model_calls(mock_bedrock_runtime)

    with patch(
        "src.service.analysis_resume.git_ops.fetch_specific_sha",
        side_effect=GitCommandError("git fetch", 128, "not our ref"),
    ):
        status = resume_and_wait(service, space_id, lease)

    assert status["status"] == "FAILED"
    assert status["failure_reason"] == "resume_source_unavailable"
    assert (
        status["error"] == "The analysed source is no longer available. Start the analysis again."
    )
    assert model_calls(mock_bedrock_runtime) == calls_before
    assert read_checkpoint(service, space_id) is None
    assert service.space_lock.peek(space_id) is None


def test_interrupted_acquire_restarts_acquisition_git(service, git_remote, isolated_vector_store):
    first_commit = head_commit(git_remote)
    space_id, lease = create_space_and_die(service, die_at="acquire")
    assert read_checkpoint(service, space_id)["completed_phases"] == []
    commit_to_remote(git_remote, "later.py")

    status = resume_and_wait(service, space_id, lease)

    assert status["status"] == "READY", status
    assert status["git_commit_hash"] == head_commit(git_remote) != first_commit


def test_interrupted_acquire_upload_extracts_the_zip_again(
    service, mock_s3, tmp_path, isolated_vector_store
):
    space_id, lease = create_upload_space_and_die(service, mock_s3, tmp_path, die_at="acquire")

    status = resume_and_wait(service, space_id, lease)

    assert status["status"] == "READY", status
    assert status["source_type"] == "upload"
    assert status["vector_count"] > 0


def test_interrupted_acquire_upload_zip_missing_fails(
    service, mock_s3, tmp_path, isolated_vector_store, mock_bedrock_runtime
):
    space_id, lease = create_upload_space_and_die(service, mock_s3, tmp_path, die_at="acquire")
    mock_s3.delete_object(Bucket=BUCKET, Key=service._upload_s3_key(space_id))
    calls_before = model_calls(mock_bedrock_runtime)

    status = resume_and_wait(service, space_id, lease)

    assert (status["status"], status["failure_reason"]) == ("FAILED", "resume_source_unavailable")
    assert model_calls(mock_bedrock_runtime) == calls_before
    assert read_checkpoint(service, space_id) is None


def test_an_upload_analysis_resumes_from_its_stored_archive(
    service, mock_s3, tmp_path, isolated_vector_store
):
    space_id, lease = create_upload_space_and_die(service, mock_s3, tmp_path, die_at="summarize")
    assert not service.kb_manager.s3_client.list_objects_v2(
        Bucket=BUCKET, Prefix=service._upload_s3_key(space_id)
    ).get("Contents")

    status = resume_and_wait(service, space_id, lease)

    assert status["status"] == "READY", status
    assert status["space_name"] == "resume-upload"
    assert status["vector_count"] > 0


def test_a_run_stopped_before_it_ran_analyze_parses_again_from_the_restored_source(
    service, git_remote, isolated_vector_store
):
    expected = uninterrupted_outcome(service, git_remote, isolated_vector_store)
    space_id, lease = create_space_and_die(service, die_at="analyze")
    assert read_checkpoint(service, space_id)["completed_phases"] == ["acquire"]

    status = resume_and_wait(service, space_id, lease)

    assert status["status"] == "READY", status
    assert outcome_of(service, space_id, isolated_vector_store, git_remote) == expected


def test_stop_during_a_resumed_run_ends_it_stopped_and_clears_its_checkpoint(
    service, git_remote, isolated_vector_store
):
    space_id, lease = create_space_and_die(service, die_at="summarize")
    taken = service.space_lock.take_over_expired(space_id, "analysis", lease.record.run_id)
    service.space_lock.request_stop(space_id)

    service.space_runs.resume_analysis(space_id, taken)
    status = wait_for_terminal_status(service, space_id)

    assert (status["status"], status["stop_reason"]) == ("FAILED", "stopped")
    assert read_checkpoint(service, space_id) is None
    assert [key for key in space_keys(service, space_id) if "/runs/" in key] == []
    assert service.space_lock.peek(space_id) is None


def test_fingerprint_mismatch_restarts_from_beginning(
    service,
    git_remote,
    isolated_vector_store,
    sequential_single_description_batches,
    mock_bedrock_runtime,
    caplog,
):
    calls_before = model_calls(mock_bedrock_runtime)
    expected = uninterrupted_outcome(service, git_remote, isolated_vector_store)
    calls_of_uninterrupted_run = model_calls(mock_bedrock_runtime) - calls_before
    space_id, lease = create_space_and_die(service, die_at="summarize", nth=4)
    calls_before = model_calls(mock_bedrock_runtime)

    with (
        patch("src.service.analysis_resume.code_fingerprint", return_value="other code"),
        caplog.at_level(logging.WARNING),
    ):
        status = resume_and_wait(service, space_id, lease)

    assert status["status"] == "READY", status
    assert "analysis.resume.fingerprint_mismatch" in caplog.text
    assert model_calls(mock_bedrock_runtime) - calls_before == calls_of_uninterrupted_run
    outcome = outcome_of(service, space_id, isolated_vector_store, git_remote)
    # The discarded run's tokens are counted on top of the rerun's.
    counted = outcome["status"].pop("token_usage")["space_creation"]["totals"]["total"]
    rerun = expected["status"].pop("token_usage")["space_creation"]["totals"]["total"]
    assert counted > rerun
    assert outcome == expected


def test_a_space_that_is_no_longer_analyzing_is_not_resumed(service, git_remote):
    space_id, lease = create_space_and_die(service, die_at="summarize")
    service._write_status(space_id, {**read_status(service, space_id), "status": "READY"})

    taken = service.space_lock.take_over_expired(space_id, "analysis", lease.record.run_id)
    service.space_runs.resume_analysis(space_id, taken)

    assert read_status(service, space_id)["status"] == "READY"
    assert read_checkpoint(service, space_id) is None
    assert service.space_lock.peek(space_id) is None


def test_a_space_without_a_checkpoint_is_not_resumed(service, git_remote):
    space_id, lease = create_space_and_die(service, die_at="summarize")
    service.space_lock.store.delete(CHECKPOINT_KEY.format(space_id=space_id))

    taken = service.space_lock.take_over_expired(space_id, "analysis", lease.record.run_id)
    service.space_runs.resume_analysis(space_id, taken)

    assert read_status(service, space_id)["status"] == "SUMMARIZING"
    assert service.space_lock.peek(space_id) is None


def test_resume_switched_off_marks_the_lease_expired(service, git_remote, mock_bedrock_runtime):
    space_id, lease = create_space_and_die(service, die_at="summarize")
    calls_before = model_calls(mock_bedrock_runtime)

    with patch("src.service.analysis_resume.require_config", return_value=False):
        taken = service.space_lock.take_over_expired(space_id, "analysis", lease.record.run_id)
        service.space_runs.resume_analysis(space_id, taken)

    status = read_status(service, space_id)
    assert (status["status"], status["failure_reason"]) == ("FAILED", "lease_expired")
    assert read_checkpoint(service, space_id) is None
    assert service.space_lock.peek(space_id) is None
    assert model_calls(mock_bedrock_runtime) == calls_before


def test_resume_is_deferred_when_every_pipeline_slot_is_taken(service, git_remote):
    space_id, lease = create_space_and_die(service, die_at="summarize")
    taken = service.space_lock.take_over_expired(space_id, "analysis", lease.record.run_id)

    with patch(
        "src.service.analysis_resume.pipeline_pool",
        return_value=SimpleNamespace(reserve=_full_pool),
    ):
        service.space_runs.resume_analysis(space_id, taken)

    assert read_status(service, space_id)["status"] == "SUMMARIZING"
    assert read_checkpoint(service, space_id) is not None
    assert service.space_lock.peek(space_id).is_expired(datetime.now(timezone.utc))


@contextmanager
def _full_pool(kind, target=None):
    raise PipelineCapacityError(limit=1, retry_after=1)
    yield


def test_two_replicas_only_one_takes_the_interrupted_analysis_over(service, git_remote):
    space_id, lease = create_space_and_die(service, die_at="summarize")

    takers = [
        service.space_lock.take_over_expired(space_id, "analysis", lease.record.run_id)
        for _ in range(2)
    ]

    assert len([taker for taker in takers if taker is not None]) == 1


def test_the_resume_setting_has_an_environment_override(monkeypatch):
    monkeypatch.setenv("CODEKB_ANALYSIS_RESUME_ENABLED", "false")
    manager = ConfigurationManager()
    manager.load_configuration()

    assert manager.get_config_value("analysis.resume.enabled") is False


class TestRestoreSource:
    def stored_archive(self, service, mock_s3, tmp_path) -> tuple[str, str]:
        repository = build_fixture_repo(tmp_path / "source", FIXTURE_FILES, git=False)
        space_id = "restore-space"
        support_archive = tmp_path / "tree.tar.gz"
        with tarfile.open(support_archive, "w:gz") as archive:
            archive.add(repository, arcname=".")
        mock_s3.put_object(
            Bucket=BUCKET, Key=f"spaces/{space_id}/source.tar.gz", Body=support_archive.read_bytes()
        )
        etag = mock_s3.head_object(Bucket=BUCKET, Key=f"spaces/{space_id}/source.tar.gz")["ETag"]
        return space_id, etag

    def test_extracts_the_archive_that_has_the_recorded_etag(self, service, mock_s3, tmp_path):
        space_id, etag = self.stored_archive(service, mock_s3, tmp_path)
        destination = tmp_path / "restored"
        destination.mkdir()

        reason = restore_source(service.kb_manager, space_id, destination, etag)

        assert reason is None
        assert (destination / "src" / "parser_test_python.py").is_file()

    def test_refuses_an_archive_that_is_no_longer_the_recorded_one(
        self, service, mock_s3, tmp_path
    ):
        space_id, _ = self.stored_archive(service, mock_s3, tmp_path)
        destination = tmp_path / "restored"
        destination.mkdir()

        reason = restore_source(service.kb_manager, space_id, destination, '"not-the-etag"')

        assert reason == "etag_mismatch"
        assert list(destination.iterdir()) == []

    def test_reports_a_missing_archive(self, service, mock_s3, tmp_path):
        destination = tmp_path / "restored"
        destination.mkdir()

        assert restore_source(service.kb_manager, "no-such-space", destination, '"x"') == (
            "archive_missing"
        )

    def test_reports_an_archive_that_cannot_be_read(self, service, mock_s3, tmp_path):
        mock_s3.put_object(
            Bucket=BUCKET, Key="spaces/broken-space/source.tar.gz", Body=b"not a tar"
        )
        etag = mock_s3.head_object(Bucket=BUCKET, Key="spaces/broken-space/source.tar.gz")["ETag"]
        destination = tmp_path / "restored"
        destination.mkdir()

        assert restore_source(service.kb_manager, "broken-space", destination, etag) == (
            "archive_unreadable"
        )


def test_resumed_summarization_reports_progress_over_the_original_total(
    service, git_remote, isolated_vector_store, sequential_single_description_batches
):
    space_id, lease = create_space_and_die(service, die_at="summarize", nth=4)
    reported: list[tuple[int, int]] = []
    real_update = CodeKBService._update_pipeline_status

    def record_progress(self, space_id, status, step, step_status, extra=None, **keywords):
        if extra and "summarize_total" in extra:
            reported.append((extra["summarize_done"], extra["summarize_total"]))
        return real_update(self, space_id, status, step, step_status, extra, **keywords)

    with patch.object(CodeKBService, "_update_pipeline_status", record_progress):
        status = resume_and_wait(service, space_id, lease)

    assert {total for _, total in reported} == {status["vector_count"]}
    assert max(done for done, _ in reported) == status["vector_count"]


def test_the_sweeper_resumes_an_analysis_interrupted_by_a_killed_container(
    service, git_remote, isolated_vector_store
):
    expected = uninterrupted_outcome(service, git_remote, isolated_vector_store)
    space_id, _ = create_space_and_die(service, die_at="summarize")

    report = sweep_only(service, space_id)

    assert report.resumed == 1
    wait_for_status(service, space_id, "READY")
    assert outcome_of(service, space_id, isolated_vector_store, git_remote) == expected


def test_an_analysis_handed_over_at_shutdown_is_resumed_by_another_replica(
    service, git_remote, isolated_vector_store
):
    expected = uninterrupted_outcome(service, git_remote, isolated_vector_store)
    space_id, _ = create_space_and_die(service, die_at="summarize")

    assert mark_runs_interrupted(service) == 1
    pending = read_status(service, space_id)
    assert (pending["status"], pending["failure_reason"], pending["resume_pending"]) == (
        "FAILED",
        "shutdown",
        True,
    )
    CodeKBService._instance = None
    other_replica = CodeKBService.instance()
    report = sweep_only(other_replica, space_id)

    assert report.resumed == 1
    status = wait_for_status(other_replica, space_id, "READY")
    assert "resume_pending" not in status and "failure_reason" not in status
    assert outcome_of(other_replica, space_id, isolated_vector_store, git_remote) == expected


def test_a_stop_while_resume_pending_keeps_the_tokens_of_the_recorded_batches(service, git_remote):
    space_id, _ = create_space_and_die(service, die_at="summarize", nth=4)
    spent = CheckpointLoader(service.space_lock.store, space_id).load_analysis().usage.totals()
    assert spent["total"] > 0

    service.space_runs.stop_run(space_id)
    sweep_only(service, space_id)

    status = read_status(service, space_id)
    assert status["stop_reason"] == "stopped"
    assert status["token_usage"]["space_creation"]["totals"] == spent


def test_stop_while_resume_pending_ends_stopped_without_model_call(
    service, git_remote, mock_bedrock_runtime
):
    space_id, _ = create_space_and_die(service, die_at="summarize")
    calls_before = model_calls(mock_bedrock_runtime)

    outcome = service.space_runs.stop_run(space_id)
    with patch("src.service.analysis_resume.pipeline_pool", side_effect=AssertionError):
        report = sweep_only(service, space_id)

    assert (outcome.stopping, outcome.operation) == (True, "analysis")
    assert report.resumed == 1
    status = read_status(service, space_id)
    assert (status["status"], status["stop_reason"], status["failure_reason"]) == (
        "FAILED",
        "stopped",
        "stopped",
    )
    assert status["error"] == "Analysis stopped by user."
    assert "resume_pending" not in status
    assert read_checkpoint(service, space_id) is None
    assert [key for key in space_keys(service, space_id) if "/runs/" in key] == []
    assert service.space_lock.peek(space_id) is None
    assert model_calls(mock_bedrock_runtime) == calls_before


BUSINESS_SPENT = {"input": 70, "output": 9, "total": 79}


@contextmanager
def business_context_costing_tokens():
    """A business-context extractor whose one call reports BUSINESS_SPENT."""
    part = {"token_usage": {"by_model": {"model-a": {"input": 70, "output": 9}}}}
    with patch("src.analysis.orchestrator.RepoBusinessContextExtractor") as extractor:
        extractor.empty_context.return_value = {}
        extractor.return_value.extract.return_value = {"domain": "billing"}
        extractor.return_value.usage_part.return_value = part
        yield


def creation_totals(service, space_id) -> dict[str, int]:
    return read_status(service, space_id)["token_usage"]["space_creation"]["totals"]


def test_a_resumed_analysis_keeps_the_business_context_tokens(service, git_remote):
    with business_context_costing_tokens():
        space_id, lease = create_space_and_die(service, die_at="business_context", omit_low=True)
    assert read_status(service, space_id)["status"] == "ANALYZING"
    resume_and_wait(service, space_id, lease)

    by_model = read_status(service, space_id)["token_usage"]["space_creation"]["by_model"]
    assert by_model["model-a"] == {"input": 70, "output": 9}


def usage_in_records(service, space_id) -> dict[str, int]:
    """What the batch records of an interrupted run hold, more than its last status write."""
    checkpoint = CheckpointLoader(service.space_lock.store, space_id).load_analysis()
    totals = checkpoint.usage.totals()
    assert totals["total"] > 0
    return totals


def test_a_resume_discarded_for_changed_code_still_counts_what_was_spent(service, git_remote):
    space_id, lease = create_space_and_die(service, die_at="summarize", nth=4)
    spent = usage_in_records(service, space_id)

    with patch("src.service.analysis_resume.code_fingerprint", return_value="other"):
        resume_and_wait(service, space_id, lease)

    status = read_status(service, space_id)
    listed = status["token_usage"]["space_creation"]
    rerun = service.start_analysis(GIT_URL, branch="main", visibility="public", summarize=True)
    wait_until(lambda: read_status(service, rerun["space_id"])["status"] == "READY", "READY")
    uninterrupted = creation_totals(service, rerun["space_id"])
    assert listed["totals"]["total"] == spent["total"] + uninterrupted["total"]


def test_switching_resume_off_keeps_the_tokens_of_the_interrupted_analysis(service, git_remote):
    space_id, _ = create_space_and_die(service, die_at="summarize", nth=4)
    spent = usage_in_records(service, space_id)

    with patch("src.service.analysis_resume.require_config", return_value=False):
        sweep_only(service, space_id)

    assert read_status(service, space_id)["status"] == "FAILED"
    assert creation_totals(service, space_id) == spent
