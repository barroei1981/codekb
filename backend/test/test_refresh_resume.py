"""Refresh resume (FR-11): cloning at a recorded commit, the checkpoint, and the resume path.

The git cases run real git against a local repository; the S3 cases run against the in-memory
fakes of the test harness.
"""

import os
import subprocess
from unittest.mock import patch

import pytest

from src.analysis import git_ops
from src.analysis.errors import GitCommandError
from src.analysis.refresh import clone_diff
from test.refresh_characterization_support import RemoteRepository

LOCAL_GIT_ENV = {**os.environ, "GIT_ALLOW_PROTOCOL": "file"}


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
