"""Refresh resume (FR-11): cloning at a recorded commit, the checkpoint, and the resume path.

The git cases run real git against a local repository; the S3 cases run against the in-memory
fakes of the test harness.
"""

import json
import os
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest

from src.analysis import git_ops
from src.analysis.errors import GitCommandError, LockLost, RunStopped
from src.analysis.refresh import clone_diff
from src.analysis.code_analyzer import CodeAnalyzer
from src.analysis.refresh_orchestrator import RefreshOrchestrator
from src.analysis.run_checkpoint import (
    CheckpointLoader,
    CheckpointWriter,
    RefreshCheckpoint,
    code_fingerprint,
    fingerprint_of,
)
from src.core.token_usage import TokenUsage
from src.persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError
from src.persistence.knowledge_base_manager import KnowledgeBaseManager
from src.service.codekb_service import CodeKBService
from src.service.errors import PipelineCapacityError
from src.service.run_recovery import mark_runs_interrupted
from src.service.git_access import build_git_env
from src.service.space_lock import LeaseKeeper, RunControl, SpaceLock
from src.vector.s3_vectors_client import S3VectorsClient
from test import refresh_characterization_support as support
from test.run_recovery_support import sweep_only, wait_for_status
from test.refresh_characterization_support import (
    BUCKET,
    TREE_V1,
    TREE_V2_CHANGES,
    RemoteRepository,
    create_space_at,
    describe_vector_store,
    open_refresh_run,
    read_space_object,
    read_status,
    snapshot_space_objects,
    wait_for_ready,
    write_status,
)

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)

WAIT_SECONDS = 20.0
POLL_INTERVAL_SECONDS = 0.02
LOCAL_GIT_ENV = {**os.environ, "GIT_ALLOW_PROTOCOL": "file"}
PHASES_UP_TO_COMMIT = (
    "clone",
    "remediate_depth",
    "refresh_diff",
    "language_set",
    "parse_changed",
    "merge",
    "rebuild_call_graph",
    "summarize_changed",
    "vector_deletes",
    "stage_kb",
    "commit_kb",
)


@pytest.fixture
def remote_with_two_commits(tmp_path):
    """A remote whose branch has moved on since ``first_commit``."""
    repository = RemoteRepository(tmp_path / "remote")
    first_commit = repository.commit({"app.py": "VERSION = 1\n"}, "first")
    second_commit = repository.commit({"app.py": "VERSION = 2\n"}, "second")
    return repository, first_commit, second_commit


def head_of(checkout) -> str:
    return subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_checkout_detached_moves_head_to_the_fetched_commit(remote_with_two_commits, tmp_path):
    repository, first_commit, second_commit = remote_with_two_commits
    checkout = tmp_path / "checkout"
    url = f"file://{repository.path}"
    assert git_ops.clone_shallow(url, "main", checkout, env=LOCAL_GIT_ENV) == second_commit
    git_ops.fetch_specific_sha(checkout, "origin", first_commit, env=LOCAL_GIT_ENV)

    git_ops.checkout_detached(checkout, first_commit, env=LOCAL_GIT_ENV)

    assert head_of(checkout) == first_commit
    assert (checkout / "app.py").read_text() == "VERSION = 1\n"


@pytest.mark.parametrize("not_a_commit", ["--force", "-b", "main; rm -rf", ""])
def test_checkout_detached_refuses_a_value_that_is_not_a_commit_id(tmp_path, not_a_commit):
    with pytest.raises(ValueError):
        git_ops.checkout_detached(tmp_path, not_a_commit, env=LOCAL_GIT_ENV)


def test_checkout_detached_reports_an_unknown_commit(remote_with_two_commits, tmp_path):
    repository, _, _ = remote_with_two_commits
    checkout = tmp_path / "checkout"
    git_ops.clone_shallow(f"file://{repository.path}", "main", checkout, env=LOCAL_GIT_ENV)

    with pytest.raises(GitCommandError):
        git_ops.checkout_detached(checkout, "0" * 40, env=LOCAL_GIT_ENV)


def test_clone_at_commit_returns_the_recorded_commit_not_head(remote_with_two_commits, tmp_path):
    repository, first_commit, second_commit = remote_with_two_commits
    checkout = tmp_path / "checkout"

    cloned = clone_diff.clone_at_commit(
        git_ops, f"file://{repository.path}", "main", checkout, first_commit, LOCAL_GIT_ENV
    )

    assert cloned == first_commit
    assert head_of(checkout) == first_commit
    assert (checkout / "app.py").read_text() == "VERSION = 1\n"


def test_clone_at_commit_at_head_fetches_nothing(remote_with_two_commits, tmp_path):
    repository, _, second_commit = remote_with_two_commits

    with patch.object(git_ops, "fetch_specific_sha") as fetch:
        cloned = clone_diff.clone_at_commit(
            git_ops,
            f"file://{repository.path}",
            "main",
            tmp_path / "checkout",
            second_commit,
            LOCAL_GIT_ENV,
        )

    assert cloned == second_commit
    fetch.assert_not_called()


def test_clone_at_commit_reports_a_commit_the_remote_no_longer_has(
    remote_with_two_commits, tmp_path
):
    repository, _, _ = remote_with_two_commits

    with pytest.raises(GitCommandError):
        clone_diff.clone_at_commit(
            git_ops,
            f"file://{repository.path}",
            "main",
            tmp_path / "checkout",
            "1" * 40,
            LOCAL_GIT_ENV,
        )


# ── checkpoint writer and loader ──────────────────────────────────────────────


@pytest.fixture
def store(mock_s3) -> ConditionalObjectStore:
    return ConditionalObjectStore(mock_s3, BUCKET)


@pytest.fixture
def space_id() -> str:
    return f"resume-{uuid4().hex[:12]}"


def make_checkpoint(run_id: str, **changes) -> RefreshCheckpoint:
    fields = {
        "run_id": run_id,
        "code_fingerprint": "f" * 64,
        "prior_commit": "a" * 40,
        "new_commit": "b" * 40,
        "branch": "main",
        "refresh_actor_sub": "sub-1",
        "prior_state": "READY",
        "prior_vector_count": 12,
        "started_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    return RefreshCheckpoint(**{**fields, **changes})


def usage_of(input_tokens: int) -> TokenUsage:
    usage = TokenUsage()
    usage.add("model-a", input=input_tokens, output=1)
    return usage


def stored_keys(store, space_id) -> list[str]:
    return store.list_keys(f"spaces/{space_id}/")


def test_put_json_replaces_an_existing_object(store, space_id):
    key = f"spaces/{space_id}/x.json"
    store.put_json(key, {"n": 1})
    store.put_json(key, {"n": 2})

    assert store.read_json(key)[0] == {"n": 2}


def test_loader_finds_no_checkpoint_in_a_space_without_one(store, space_id):
    assert CheckpointLoader(store, space_id).load() is None


def test_loader_returns_the_checkpoint_outputs_and_summaries_the_writer_stored(store, space_id):
    writer = CheckpointWriter(store, space_id, "run-1")
    writer.start(make_checkpoint("run-1"))
    writer.phase_completed("clone")
    writer.phase_completed("parse_changed", {"parsed_components": []})
    writer.batch_completed(0, {"c1": "first"}, usage_of(10))
    writer.batch_completed(1, {"c2": "second"}, usage_of(25))

    state = CheckpointLoader(store, space_id).load()

    assert state.checkpoint.completed_phases == ["clone", "parse_changed"]
    assert state.checkpoint.new_commit == "b" * 40
    assert state.checkpoint.refresh_actor_sub == "sub-1"
    assert state.outputs == {"parse_changed": {"parsed_components": []}}
    assert state.summarized == {"c1": "first", "c2": "second"}
    assert state.usage.totals()["input"] == 25


def test_checkpoint_without_kind_reads_as_refresh(store, space_id):
    writer = CheckpointWriter(store, space_id, "run-1")
    writer.start(make_checkpoint("run-1"))
    key = f"spaces/{space_id}/refresh-checkpoint.json"
    body, _ = store.read_json(key)
    del body["kind"]
    store.put_json(key, body)

    assert CheckpointLoader(store, space_id).load().checkpoint.run_id == "run-1"


def test_loader_ignores_a_checkpoint_of_another_kind(store, space_id):
    store.put_json(
        f"spaces/{space_id}/refresh-checkpoint.json",
        {**make_checkpoint("run-1").to_json(), "kind": "analysis"},
    )

    assert CheckpointLoader(store, space_id).load() is None


def test_loader_reports_a_checkpoint_it_cannot_read(store, space_id):
    store.put_json(f"spaces/{space_id}/refresh-checkpoint.json", {"kind": "refresh"})

    with pytest.raises(ConditionalStoreError):
        CheckpointLoader(store, space_id).load()


def test_a_phase_is_recorded_only_after_the_checkpoint_started(store, space_id):
    writer = CheckpointWriter(store, space_id, "run-1")

    writer.phase_completed("clone", {"x": 1})
    writer.batch_completed(0, {"c1": "d"}, usage_of(1))

    assert stored_keys(store, space_id) == []


def test_discard_deletes_the_checkpoint_and_every_output_of_the_run(store, space_id):
    writer = CheckpointWriter(store, space_id, "run-1")
    writer.start(make_checkpoint("run-1"))
    writer.phase_completed("merge", {"a": 1})
    writer.batch_completed(0, {"c1": "d"}, usage_of(1))
    other_run_key = f"spaces/{space_id}/runs/run-2/merge.json"
    store.put_json(other_run_key, {"a": 1})

    writer.discard()

    assert stored_keys(store, space_id) == [other_run_key]
    assert not writer.started


def test_an_output_that_cannot_be_stored_stops_the_checkpoint_from_advancing(store, space_id):
    writer = CheckpointWriter(store, space_id, "run-1")
    writer.start(make_checkpoint("run-1"))
    writer.phase_completed("clone")
    real_put = ConditionalObjectStore.put_json

    def refuse_the_merge_output(self, key, body):
        if key.endswith("/merge.json"):
            raise ConditionalStoreError("bucket unavailable")
        real_put(self, key, body)

    with patch.object(ConditionalObjectStore, "put_json", refuse_the_merge_output):
        writer.phase_completed("merge", {"a": 1})
    writer.phase_completed("rebuild_call_graph", {"b": 2})

    state = CheckpointLoader(store, space_id).load()
    assert state.checkpoint.completed_phases == ["clone"]
    assert state.outputs == {}


def test_a_checkpoint_that_cannot_be_started_leaves_the_run_unrecorded(store, space_id):
    writer = CheckpointWriter(store, space_id, "run-1")

    with patch.object(ConditionalObjectStore, "put_json", side_effect=ConditionalStoreError("x")):
        writer.start(make_checkpoint("run-1"))
    writer.phase_completed("clone")

    assert not writer.started
    assert stored_keys(store, space_id) == []


def test_fingerprint_follows_the_content_of_the_source(tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "default.yaml").write_text("a: 1\n")
    (tmp_path / "module.py").write_text("VALUE = 1\n")
    before = fingerprint_of(tmp_path)

    assert fingerprint_of(tmp_path) == before
    (tmp_path / "module.py").write_text("VALUE = 2\n")
    assert fingerprint_of(tmp_path) != before
    (tmp_path / "module.py").write_text("VALUE = 1\n")
    (tmp_path / "core" / "default.yaml").write_text("a: 2\n")
    assert fingerprint_of(tmp_path) != before


def test_the_fingerprint_of_this_process_is_a_sha256_digest():
    assert len(code_fingerprint()) == 64
    int(code_fingerprint(), 16)


# ── the lock flag ─────────────────────────────────────────────────────────────


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


def test_run_control_flags_the_lock_as_holding_a_checkpoint(store, space_id):
    lock = SpaceLock(store, lease_seconds=120, renew_seconds=30, stop_poll_seconds=0)
    with lock.hold(space_id, "refresh") as lease:
        keeper = LeaseKeeper(lock, lease)
        control = RunControl(lock, lease, keeper, poll_seconds=0)

        control.mark_checkpoint()

        assert lock.peek(space_id).checkpoint is True


def test_run_control_reports_a_lock_another_replica_took_over(store, space_id):
    clock = FakeClock()
    lock = SpaceLock(
        store, lease_seconds=120, renew_seconds=30, stop_poll_seconds=0, clock=clock
    )
    lease = lock.acquire(space_id, "refresh")
    control = RunControl(lock, lease, LeaseKeeper(lock, lease), poll_seconds=0)
    clock.now += timedelta(seconds=121)
    assert lock.take_over_expired(space_id, "refresh", "taker-run") is not None

    with pytest.raises(LockLost):
        control.mark_checkpoint()


# ── the refresh driver writes the checkpoint ──────────────────────────────────


class CheckpointWatchingControl:
    """Stands in for RunControl: records the stored checkpoint at each safe point."""

    def __init__(self, loader, *, stop_at=None, lose_lease_at=None) -> None:
        self._loader = loader
        self._stop_at = stop_at
        self._lose_lease_at = lose_lease_at
        self.states = {}
        self.checkpoint_marks = []

    def checkpoint(self, safe_point: str) -> None:
        self.states[safe_point] = self._loader.load()
        if safe_point == self._stop_at:
            raise RunStopped(safe_point)
        if safe_point == self._lose_lease_at:
            raise LockLost(safe_point)

    def mark_checkpoint(self) -> None:
        self.checkpoint_marks.append(self._loader.load())


def prepare_incremental_refresh(service, git_remote):
    """A summarized space one commit behind the remote, with the refresh already claimed."""
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    git_remote.commit(TREE_V2_CHANGES, "modify, add and remove one file")
    return space_id, open_refresh_run(service, space_id)


def refresh_with_checkpoint(service, space_id, prior_status, *, stop_at=None, lose_lease_at=None):
    store = ConditionalObjectStore(service.kb_manager.s3_client, BUCKET)
    control = CheckpointWatchingControl(
        CheckpointLoader(store, space_id), stop_at=stop_at, lose_lease_at=lose_lease_at
    )
    result = RefreshOrchestrator(
        space_id,
        prior_status,
        kb_manager=service.kb_manager,
        vectors_client=S3VectorsClient(),
        codekb_service=service,
        control=control,
        checkpoint=CheckpointWriter(store, space_id, "run-under-test"),
        refresh_actor_sub="sub-1",
    ).run()
    return result, control, store


def test_checkpoint_names_every_phase_completed_before_the_next_one_starts(service, git_remote):
    space_id, prior_status = prepare_incremental_refresh(service, git_remote)

    result, control, _ = refresh_with_checkpoint(service, space_id, prior_status)

    assert result.final_error_step is None
    assert control.states["clone"] is None
    for index, phase in enumerate(PHASES_UP_TO_COMMIT[1:], start=1):
        assert control.states[phase].checkpoint.completed_phases == list(
            PHASES_UP_TO_COMMIT[:index]
        ), phase


def test_checkpoint_records_the_run_and_the_commits_it_is_about(service, git_remote):
    space_id, prior_status = prepare_incremental_refresh(service, git_remote)
    prior_commit = prior_status["git_commit_hash"]

    _, control, _ = refresh_with_checkpoint(service, space_id, prior_status)

    checkpoint = control.states["remediate_depth"].checkpoint
    assert checkpoint.run_id == "run-under-test"
    assert checkpoint.prior_commit == prior_commit
    assert checkpoint.new_commit == git_remote.commits()[0]
    assert checkpoint.branch == "main"
    assert checkpoint.refresh_actor_sub == "sub-1"
    assert checkpoint.prior_state == "READY"
    assert checkpoint.code_fingerprint == code_fingerprint()


def test_the_lock_is_flagged_once_the_first_checkpoint_is_stored(service, git_remote):
    space_id, prior_status = prepare_incremental_refresh(service, git_remote)

    _, control, _ = refresh_with_checkpoint(service, space_id, prior_status)

    assert len(control.checkpoint_marks) == 1
    assert control.checkpoint_marks[0].checkpoint.completed_phases == []


def test_phase_outputs_are_stored_before_the_phase_is_named_completed(service, git_remote):
    space_id, prior_status = prepare_incremental_refresh(service, git_remote)

    _, control, _ = refresh_with_checkpoint(service, space_id, prior_status)

    outputs = control.states["commit_kb"].outputs
    assert set(outputs) == {
        "parse_changed",
        "merge",
        "rebuild_call_graph",
        "summarize_changed",
        "vector_deletes",
        "stage_kb",
    }
    assert outputs["parse_changed"]["parsed_components"]
    assert outputs["merge"]["refresh_plan"]["changed_component_ids"]
    assert outputs["rebuild_call_graph"]["merged_components"]
    assert outputs["rebuild_call_graph"]["call_graph"]
    assert outputs["summarize_changed"]["summarized_descriptions"]


def test_every_summarized_description_is_stored_with_the_usage_spent(service, git_remote):
    space_id, prior_status = prepare_incremental_refresh(service, git_remote)

    _, control, _ = refresh_with_checkpoint(service, space_id, prior_status)

    state = control.states["vector_deletes"]
    assert state.summarized
    assert state.summarized == state.outputs["summarize_changed"]["summarized_descriptions"]
    assert state.usage.totals()["input"] > 0


def test_checkpoint_discarded_on_ready(service, git_remote):
    space_id, prior_status = prepare_incremental_refresh(service, git_remote)

    result, _, store = refresh_with_checkpoint(service, space_id, prior_status)

    assert result.final_error_step is None
    assert read_status(service, space_id)["status"] == "READY"
    assert [key for key in stored_keys(store, space_id) if "checkpoint" in key or "/runs/" in key] == []


def test_checkpoint_discarded_when_the_run_is_stopped(service, git_remote):
    space_id, prior_status = prepare_incremental_refresh(service, git_remote)

    result, control, store = refresh_with_checkpoint(
        service, space_id, prior_status, stop_at="stage_kb"
    )

    assert result.final_error_reason == "stopped"
    assert control.states["stage_kb"] is not None
    assert [key for key in stored_keys(store, space_id) if "checkpoint" in key or "/runs/" in key] == []


def test_checkpoint_discarded_when_the_run_fails(service, git_remote):
    space_id, prior_status = prepare_incremental_refresh(service, git_remote)

    with patch.object(RefreshOrchestrator, "_step_stage_kb", side_effect=RuntimeError("boom")):
        result, _, store = refresh_with_checkpoint(service, space_id, prior_status)

    assert result.final_error_reason == "unexpected_error"
    assert [key for key in stored_keys(store, space_id) if "checkpoint" in key or "/runs/" in key] == []


def test_a_run_that_lost_its_lease_leaves_the_checkpoint_to_the_replica_that_took_over(
    service, git_remote
):
    space_id, prior_status = prepare_incremental_refresh(service, git_remote)

    _, _, store = refresh_with_checkpoint(
        service, space_id, prior_status, lose_lease_at="stage_kb"
    )

    state = CheckpointLoader(store, space_id).load()
    assert state.checkpoint.completed_phases[-1] == "vector_deletes"
    assert "summarize_changed" in state.outputs


def test_a_checkpoint_that_cannot_be_written_does_not_fail_the_refresh(service, git_remote):
    space_id, prior_status = prepare_incremental_refresh(service, git_remote)

    with patch.object(ConditionalObjectStore, "put_json", side_effect=ConditionalStoreError("down")):
        result, control, store = refresh_with_checkpoint(service, space_id, prior_status)

    assert result.final_error_step is None
    assert read_status(service, space_id)["status"] == "READY"
    assert control.checkpoint_marks == []
    assert [key for key in stored_keys(store, space_id) if "checkpoint" in key or "/runs/" in key] == []


def test_a_refresh_started_through_the_service_records_a_checkpoint_under_its_lock_run(
    service, git_remote
):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    git_remote.commit(TREE_V2_CHANGES, "modify, add and remove one file")
    started: list[RefreshCheckpoint] = []
    flagged: list[str] = []
    real_start = CheckpointWriter.start
    real_mark = SpaceLock.mark_checkpoint

    def record_start(writer, checkpoint):
        started.append(checkpoint)
        real_start(writer, checkpoint)

    def record_mark(lock, lease):
        flagged.append(lease.record.run_id)
        return real_mark(lock, lease)

    with (
        patch.object(CheckpointWriter, "start", record_start),
        patch.object(SpaceLock, "mark_checkpoint", record_mark),
    ):
        service.refresh_space(space_id, actor="someone", actor_sub="sub-1")
        wait_for_ready(service, space_id)

    assert [checkpoint.refresh_actor_sub for checkpoint in started] == ["sub-1"]
    assert flagged == [started[0].run_id]
    store = ConditionalObjectStore(service.kb_manager.s3_client, BUCKET)
    assert [key for key in stored_keys(store, space_id) if "checkpoint" in key or "/runs/" in key] == []
    assert service.space_lock.peek(space_id) is None


# ── the lease can be let run out ──────────────────────────────────────────────


def test_an_expired_lease_can_be_taken_over_by_exactly_one_replica(store, space_id):
    lock = SpaceLock(store, lease_seconds=120, renew_seconds=30, stop_poll_seconds=0)
    lease = lock.acquire(space_id, "refresh", "run-1")
    assert lock.take_over_expired(space_id, "refresh", "run-1") is None

    lock.expire(lease)

    winners = [
        taker
        for taker in ("first", "second")
        if lock.take_over_expired(space_id, "refresh", "run-1") is not None
    ]
    assert len(winners) == 1


# ── a refresh resumes from its checkpoint ─────────────────────────────────────


class ContainerDied(BaseException):
    """Raised where a killed container would simply stop: nothing after it runs on that replica."""


class DyingControl:
    """Stands in for RunControl and dies at a named safe point, or at its nth summarization one."""

    def __init__(self, lock, lease, *, die_at: str, nth: int = 1) -> None:
        self._lock = lock
        self._lease = lease
        self._die_at = die_at
        self._remaining = nth

    def checkpoint(self, safe_point: str) -> None:
        if safe_point == self._die_at:
            self._remaining -= 1
            if self._remaining == 0:
                raise ContainerDied(safe_point)

    def mark_checkpoint(self) -> None:
        self._lock.mark_checkpoint(self._lease)


def save_space(service, space_id) -> dict[str, bytes]:
    s3 = service.kb_manager.s3_client
    prefix = f"spaces/{space_id}/"
    keys = [item["Key"] for item in s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix)["Contents"]]
    return {key: s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() for key in keys}


def restore_space(service, space_id, saved, vector_store, saved_vectors) -> None:
    s3 = service.kb_manager.s3_client
    store = ConditionalObjectStore(s3, BUCKET)
    for key in store.list_keys(f"spaces/{space_id}/"):
        store.delete(key)
    for key, body in saved.items():
        s3.put_object(Bucket=BUCKET, Key=key, Body=body)
    vector_store.clear()
    vector_store.update(saved_vectors)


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


def outcome_of(service, space_id, vector_store) -> dict:
    """What a finished refresh leaves, without the moments it happened at."""
    status = read_status(service, space_id)
    result = {key: value for key, value in status["refresh_result"].items() if key != "duration_s"}
    usage = status["token_usage"]["space_refresh"]
    return {
        "status": {
            key: status[key]
            for key in (
                "status",
                "git_commit_hash",
                "component_count",
                "vector_count",
                "languages",
                "statistics",
                "refresh_errors",
            )
        },
        "refresh_result": result,
        "tokens": usage["cumulative"]["totals"],
        "objects": snapshot_space_objects(service, space_id),
        "vectors": describe_vector_store(vector_store),
    }


def crash_refresh(service, space_id, prior_status, *, die_at: str, nth: int = 1):
    """Run a refresh on this thread until its container 'dies'; leave what a crash would leave."""
    lock = service.space_lock
    lease = lock.acquire(space_id, "refresh")
    control = DyingControl(lock, lease, die_at=die_at, nth=nth)
    orchestrator = RefreshOrchestrator(
        space_id,
        prior_status,
        kb_manager=service.kb_manager,
        vectors_client=S3VectorsClient(),
        codekb_service=service,
        control=control,
        checkpoint=CheckpointWriter(lock.store, space_id, lease.record.run_id),
        refresh_actor_sub="sub-1",
    )
    # A killed process runs no clean-up, so the checkpoint it wrote stays.
    with patch.object(CheckpointWriter, "discard"), pytest.raises(ContainerDied):
        orchestrator.run()
    lock.expire(lease)
    return lease


def take_over(service, space_id, lease):
    """What the replica that found the expired lease does: claim it under the run's id."""
    deadline = time.monotonic() + WAIT_SECONDS
    while (
        taken := service.space_lock.take_over_expired(space_id, "refresh", lease.record.run_id)
    ) is None:
        assert time.monotonic() < deadline, "the expired lease was never taken over"
        time.sleep(POLL_INTERVAL_SECONDS)
    return taken


def resume_and_wait(service, space_id, lease):
    service.space_runs.resume_refresh(space_id, take_over(service, space_id, lease))
    return wait_for_ready(service, space_id)


@pytest.fixture
def one_description_per_batch(monkeypatch):
    from src.core import config

    real_require_config = config.require_config
    monkeypatch.setattr(
        config,
        "require_config",
        lambda key, *rest: 1 if key == "summarization.batch_size" else real_require_config(key, *rest),
    )


@pytest.fixture
def interrupted_space(service, git_remote, isolated_vector_store, one_description_per_batch):
    """A space one commit behind its remote, and what is needed to rewind it before a refresh."""
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    git_remote.commit(TREE_V2_CHANGES, "modify, add and remove one file")
    saved = save_space(service, space_id)
    saved_vectors = dict(isolated_vector_store)

    def rewind() -> None:
        restore_space(service, space_id, saved, isolated_vector_store, saved_vectors)

    return space_id, rewind


def uninterrupted_outcome(service, space_id, rewind, vector_store):
    rewind()
    prior_status = open_refresh_run(service, space_id)
    result = RefreshOrchestrator(
        space_id,
        prior_status,
        kb_manager=service.kb_manager,
        vectors_client=S3VectorsClient(),
        codekb_service=service,
    ).run()
    assert result.final_error_step is None
    outcome = outcome_of(service, space_id, vector_store)
    rewind()
    return outcome


def test_resume_after_parse_equals_uninterrupted_run(
    service, interrupted_space, isolated_vector_store
):
    space_id, rewind = interrupted_space
    expected = uninterrupted_outcome(service, space_id, rewind, isolated_vector_store)
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="merge")

    status = resume_and_wait(service, space_id, lease)

    assert status["resumed"] is True
    assert outcome_of(service, space_id, isolated_vector_store) == expected


def test_resume_after_summarize_batch_calls_model_only_for_rest(
    service, interrupted_space, isolated_vector_store, mock_bedrock_runtime, mock_s3vectors
):
    space_id, rewind = interrupted_space
    calls_before = model_calls(mock_bedrock_runtime)
    expected = uninterrupted_outcome(service, space_id, rewind, isolated_vector_store)
    calls_of_uninterrupted_run = model_calls(mock_bedrock_runtime) - calls_before
    assert calls_of_uninterrupted_run >= 2
    prior_status = open_refresh_run(service, space_id)
    calls_before = model_calls(mock_bedrock_runtime)
    puts_before = len(mock_s3vectors.put_vectors.call_args_list)

    lease = crash_refresh(service, space_id, prior_status, die_at="summarize", nth=2)
    calls_of_first_run = model_calls(mock_bedrock_runtime) - calls_before
    described_by_first_run = vectors_put(mock_s3vectors, puts_before)
    calls_before = model_calls(mock_bedrock_runtime)
    puts_before = len(mock_s3vectors.put_vectors.call_args_list)
    resume_and_wait(service, space_id, lease)

    calls_of_resumed_run = model_calls(mock_bedrock_runtime) - calls_before
    described_by_resumed_run = vectors_put(mock_s3vectors, puts_before)
    assert 0 < calls_of_first_run < calls_of_uninterrupted_run
    assert calls_of_first_run + calls_of_resumed_run == calls_of_uninterrupted_run
    assert set(described_by_first_run).isdisjoint(described_by_resumed_run)
    assert outcome_of(service, space_id, isolated_vector_store) == expected


def test_resume_clones_recorded_commit_not_head(service, git_remote, interrupted_space):
    space_id, _ = interrupted_space
    recorded_commit = git_remote.commits()[0]
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="merge")
    git_remote.commit({"core/later.py": "def pushed_while_interrupted():\n    return 1\n"}, "later")

    status = resume_and_wait(service, space_id, lease)

    assert status["git_commit_hash"] == recorded_commit
    knowledge_base = json.loads(read_space_object(service, space_id, "knowledge_base.json"))
    assert not [c for c in knowledge_base["components"] if "pushed_while_interrupted" in c["id"]]


def test_the_next_refresh_picks_up_what_was_pushed_while_the_run_was_interrupted(
    service, git_remote, interrupted_space
):
    space_id, _ = interrupted_space
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="merge")
    pushed_commit = git_remote.commit(
        {"core/later.py": "def pushed_while_interrupted():\n    return 1\n"}, "later"
    )
    resume_and_wait(service, space_id, lease)

    service.refresh_space(space_id)
    status = wait_for_ready(service, space_id)

    assert status["git_commit_hash"] == pushed_commit
    assert not {"resumed", "resumed_at"} & set(status)


def push_functions_that_change_the_counts(git_remote) -> None:
    """Two more described functions and a longer tree, so a restored count differs from a stale one."""
    git_remote.commit(
        {"core/extra.py": "def extra_one():\n    return 1\n\n\ndef extra_two():\n    return 2\n"},
        "functions that change the counts",
    )


def test_resume_after_commit_kb_finishes_without_second_commit(
    service, git_remote, interrupted_space, isolated_vector_store
):
    push_functions_that_change_the_counts(git_remote)
    space_id, rewind = interrupted_space
    expected = uninterrupted_outcome(service, space_id, rewind, isolated_vector_store)
    prior_status = open_refresh_run(service, space_id)
    with patch.object(
        RefreshOrchestrator, "_step_invalidate_caches", side_effect=ContainerDied("after commit")
    ):
        lease = crash_refresh(service, space_id, prior_status, die_at="never")
    commits = []
    real_commit = KnowledgeBaseManager._commit_staging_kb

    def count_commit(manager, committed_space_id):
        commits.append(committed_space_id)
        return real_commit(manager, committed_space_id)

    with patch.object(KnowledgeBaseManager, "_commit_staging_kb", count_commit):
        resume_and_wait(service, space_id, lease)

    assert commits == []
    assert outcome_of(service, space_id, isolated_vector_store) == expected


def test_fingerprint_mismatch_restarts_from_scratch(
    service, git_remote, interrupted_space, mock_bedrock_runtime
):
    space_id, _ = interrupted_space
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="vector_deletes")
    pushed_commit = git_remote.commit(
        {"core/later.py": "def pushed_while_interrupted():\n    return 1\n"}, "later"
    )
    calls_before = model_calls(mock_bedrock_runtime)

    with patch("src.service.space_runs.code_fingerprint", return_value="other-code"):
        status = resume_and_wait(service, space_id, lease)

    assert status["git_commit_hash"] == pushed_commit
    assert model_calls(mock_bedrock_runtime) - calls_before >= 2
    store = ConditionalObjectStore(service.kb_manager.s3_client, BUCKET)
    assert [key for key in stored_keys(store, space_id) if "checkpoint" in key or "/runs/" in key] == []


def test_resume_rebuilds_the_git_credential_of_the_refreshing_user(service, interrupted_space):
    space_id, _ = interrupted_space
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="merge")

    with patch(
        "src.service.space_runs.build_git_env", wraps=build_git_env
    ) as rebuild:
        resume_and_wait(service, space_id, lease)

    rebuild.assert_called_once_with(support.GIT_URL, "sub-1")


def test_two_sweepers_one_resumes(service, interrupted_space):
    space_id, _ = interrupted_space
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="merge")
    deadline = time.monotonic() + WAIT_SECONDS
    while not service.space_lock.peek(space_id).is_expired(datetime.now(timezone.utc)):
        assert time.monotonic() < deadline
        time.sleep(POLL_INTERVAL_SECONDS)
    both_ready = threading.Barrier(2)
    leases = []

    def sweep() -> None:
        both_ready.wait(timeout=WAIT_SECONDS)
        taken = service.space_lock.take_over_expired(space_id, "refresh", lease.record.run_id)
        if taken is not None:
            leases.append(taken)
            service.space_runs.resume_refresh(space_id, taken)

    sweepers = [threading.Thread(target=sweep) for _ in range(2)]
    for sweeper in sweepers:
        sweeper.start()
    for sweeper in sweepers:
        sweeper.join(timeout=WAIT_SECONDS)
    status = wait_for_ready(service, space_id)

    assert len(leases) == 1
    assert status["resumed"] is True
    assert service.space_lock.peek(space_id) is None


def test_resume_is_deferred_when_every_pipeline_slot_is_taken(service, interrupted_space):
    space_id, _ = interrupted_space
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="merge")
    taken = take_over(service, space_id, lease)

    with patch("src.service.space_runs.pipeline_pool") as pool:
        pool.return_value.reserve.side_effect = PipelineCapacityError(1, 60)
        service.space_runs.resume_refresh(space_id, taken)

    assert service.space_lock.peek(space_id).is_expired(datetime.now(timezone.utc) + timedelta(seconds=1))
    assert read_status(service, space_id)["status"] == "REFRESHING"
    assert CheckpointLoader(service.space_lock.store, space_id).load() is not None


def test_a_space_that_is_no_longer_refreshing_is_not_resumed(service, interrupted_space):
    space_id, _ = interrupted_space
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="merge")
    write_status(service, space_id, {**prior_status, "status": "READY"})

    service.space_runs.resume_refresh(space_id, take_over(service, space_id, lease))

    assert service.space_lock.peek(space_id) is None
    assert CheckpointLoader(service.space_lock.store, space_id).load() is None
    assert read_status(service, space_id)["status"] == "READY"


def test_a_refresh_recorded_failed_by_a_shutdown_that_handed_it_over_is_resumed(
    service, interrupted_space
):
    space_id, _ = interrupted_space
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="merge")
    refreshing = read_status(service, space_id)
    write_status(
        service,
        space_id,
        {
            **refreshing,
            "status": "REFRESH_FAILED",
            "error": "[refresh] merge: interrupted by container shutdown",
            "failure_reason": "shutdown",
            "resume_pending": True,
        },
    )

    status = resume_and_wait(service, space_id, lease)

    assert status["status"] == "READY"
    assert not {"error", "failure_reason", "resume_pending"} & set(status)


def test_resume_after_parse_does_not_parse_again(service, interrupted_space):
    space_id, _ = interrupted_space
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="merge")

    with patch.object(CodeAnalyzer, "analyze_directory", side_effect=AssertionError("parsed")):
        resume_and_wait(service, space_id, lease)


def test_resume_after_vector_deletes_does_not_delete_again(
    service, interrupted_space, isolated_vector_store
):
    space_id, rewind = interrupted_space
    expected = uninterrupted_outcome(service, space_id, rewind, isolated_vector_store)
    assert expected["refresh_result"]["vectors_deleted"] > 0
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="stage_kb")

    with patch.object(S3VectorsClient, "delete_vector", side_effect=AssertionError("deleted")):
        resume_and_wait(service, space_id, lease)

    assert outcome_of(service, space_id, isolated_vector_store) == expected


def test_resume_after_stage_kb_commits_without_staging_again(
    service, git_remote, interrupted_space, isolated_vector_store
):
    push_functions_that_change_the_counts(git_remote)
    space_id, rewind = interrupted_space
    expected = uninterrupted_outcome(service, space_id, rewind, isolated_vector_store)
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="commit_kb")

    with patch.object(
        KnowledgeBaseManager, "_write_staging_kb", side_effect=AssertionError("staged")
    ):
        resume_and_wait(service, space_id, lease)

    assert outcome_of(service, space_id, isolated_vector_store) == expected


def test_the_sweeper_resumes_a_refresh_interrupted_by_a_killed_container(
    service, interrupted_space, isolated_vector_store
):
    space_id, rewind = interrupted_space
    expected = uninterrupted_outcome(service, space_id, rewind, isolated_vector_store)
    prior_status = open_refresh_run(service, space_id)
    crash_refresh(service, space_id, prior_status, die_at="merge")

    report = sweep_only(service, space_id)

    assert report.resumed == 1
    status = wait_for_status(service, space_id, "READY")
    assert status["resumed"] is True
    assert outcome_of(service, space_id, isolated_vector_store) == expected


def test_a_refresh_handed_over_at_shutdown_is_resumed_by_another_replica(
    service, interrupted_space, isolated_vector_store
):
    space_id, rewind = interrupted_space
    expected = uninterrupted_outcome(service, space_id, rewind, isolated_vector_store)
    prior_status = open_refresh_run(service, space_id)
    crash_refresh(service, space_id, prior_status, die_at="merge")

    assert mark_runs_interrupted(service) == 1
    pending = read_status(service, space_id)
    assert (pending["status"], pending["failure_reason"], pending["resume_pending"]) == (
        "REFRESH_FAILED",
        "shutdown",
        True,
    )
    CodeKBService._instance = None
    other_replica = CodeKBService.instance()
    report = sweep_only(other_replica, space_id)

    assert report.resumed == 1
    status = wait_for_status(other_replica, space_id, "READY")
    assert "resume_pending" not in status and "failure_reason" not in status
    assert outcome_of(other_replica, space_id, isolated_vector_store) == expected


def test_stop_while_resume_pending_ends_the_refresh_stopped_without_model_call(
    service, interrupted_space, mock_bedrock_runtime
):
    space_id, _ = interrupted_space
    prior_status = open_refresh_run(service, space_id)
    crash_refresh(service, space_id, prior_status, die_at="merge")
    calls_before = model_calls(mock_bedrock_runtime)

    outcome = service.space_runs.stop_run(space_id)
    sweep_only(service, space_id)

    assert (outcome.stopping, outcome.operation) == (True, "refresh")
    status = wait_for_status(service, space_id, "STOPPED")
    assert status["stop_reason"] == "stopped"
    assert status["git_commit_hash"] == prior_status["git_commit_hash"]
    assert CheckpointLoader(service.space_lock.store, space_id).load() is None
    assert [key for key in service.space_lock.store.list_keys(f"spaces/{space_id}/") if "/runs/" in key] == []
    assert model_calls(mock_bedrock_runtime) == calls_before


def test_a_stop_while_resume_pending_keeps_the_tokens_of_the_interrupted_run(
    service, interrupted_space
):
    space_id, _ = interrupted_space
    prior_status = open_refresh_run(service, space_id)
    crash_refresh(service, space_id, prior_status, die_at="stage_kb")
    spent = CheckpointLoader(service.space_lock.store, space_id).load().usage.totals()
    assert spent["total"] > 0

    service.space_runs.stop_run(space_id)
    sweep_only(service, space_id)

    status = wait_for_status(service, space_id, "STOPPED")
    assert status["token_usage"]["space_refresh"]["cumulative"]["totals"] == spent


def test_refresh_resume_switched_off_marks_the_lease_expired(
    service, interrupted_space, mock_bedrock_runtime
):
    space_id, _ = interrupted_space
    prior_status = open_refresh_run(service, space_id)
    crash_refresh(service, space_id, prior_status, die_at="merge")
    calls_before = model_calls(mock_bedrock_runtime)

    with patch("src.service.space_runs.require_config", return_value=False):
        report = sweep_only(service, space_id)

    status = read_status(service, space_id)
    assert report.resumed == 1
    assert (status["status"], status["failure_reason"]) == ("REFRESH_FAILED", "lease_expired")
    assert "resume_pending" not in status
    assert CheckpointLoader(service.space_lock.store, space_id).load() is None
    assert service.space_lock.peek(space_id) is None
    assert model_calls(mock_bedrock_runtime) == calls_before


def test_a_killed_refresh_has_recorded_its_tokens_and_resuming_does_not_count_them_twice(
    service, interrupted_space
):
    space_id, _ = interrupted_space
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="stage_kb")
    spent = CheckpointLoader(service.space_lock.store, space_id).load().usage.totals()

    killed = service.read_status(space_id)["token_usage"]["space_refresh"]
    assert killed["cumulative"]["totals"] == spent

    resume_and_wait(service, space_id, lease)

    resumed = service.read_status(space_id)["token_usage"]["space_refresh"]
    assert resumed["generation_count"] == 1
    assert resumed["cumulative"]["totals"] == spent


def crash_during_summarization(service, space_id):
    """A refresh killed between two batches: the batch records hold what was spent."""
    prior_status = open_refresh_run(service, space_id)
    lease = crash_refresh(service, space_id, prior_status, die_at="summarize", nth=3)
    spent = CheckpointLoader(service.space_lock.store, space_id).load().usage.totals()
    assert spent["total"] > 0
    return lease, spent


def test_a_refresh_resume_discarded_for_changed_code_still_counts_what_was_spent(
    service, interrupted_space
):
    space_id, _ = interrupted_space
    lease, spent = crash_during_summarization(service, space_id)

    with patch("src.service.space_runs.code_fingerprint", return_value="other"):
        resume_and_wait(service, space_id, lease)

    record = service.read_status(space_id)["token_usage"]["space_refresh"]
    rerun = record["recent"][-1]["totals"]["total"]
    assert record["cumulative"]["totals"]["total"] == spent["total"] + rerun


def test_switching_resume_off_keeps_the_tokens_of_the_interrupted_refresh(
    service, interrupted_space
):
    space_id, _ = interrupted_space
    _, spent = crash_during_summarization(service, space_id)

    with patch("src.service.space_runs.require_config", return_value=False):
        sweep_only(service, space_id)

    record = service.read_status(space_id)["token_usage"]["space_refresh"]
    assert record["cumulative"]["totals"] == spent
