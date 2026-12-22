"""Refresh resume (FR-11): cloning at a recorded commit, the checkpoint, and the resume path.

The git cases run real git against a local repository; the S3 cases run against the in-memory
fakes of the test harness.
"""

import os
import subprocess
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest

from src.analysis import git_ops
from src.analysis.errors import GitCommandError, LockLost, RunStopped
from src.analysis.refresh import clone_diff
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
from src.service.space_lock import LeaseKeeper, RunControl, SpaceLock
from src.vector.s3_vectors_client import S3VectorsClient
from test import refresh_characterization_support as support
from test.refresh_characterization_support import (
    BUCKET,
    TREE_V1,
    TREE_V2_CHANGES,
    RemoteRepository,
    create_space_at,
    open_refresh_run,
    read_status,
    wait_for_ready,
)

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)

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
