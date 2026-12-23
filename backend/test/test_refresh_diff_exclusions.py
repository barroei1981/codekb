"""Tests for exclusion filtering in the refresh diff step.

A space keeps the exclusion patterns it was created with for its whole life, so
refresh filters the git diff with the patterns recorded in the space's status.
Historical spaces, which have none recorded, use the legacy default.yaml list.
"""

import os
from pathlib import Path
from unittest.mock import MagicMock

from src.analysis.refresh_orchestrator import RefreshOrchestrator
from src.core.models import ChangeType, FileChange

CHANGES = [
    FileChange("src/app.py", ChangeType.ADDED),
    FileChange("node_modules/pkg/index.js", ChangeType.ADDED),
    FileChange(".claude/notes.py", ChangeType.MODIFIED),
    FileChange("tests/test_app.py", ChangeType.REMOVED),
]


def _run_diff(prior_status: dict) -> RefreshOrchestrator:
    git_ops = MagicMock()
    git_ops.diff_name_status.return_value = list(CHANGES)
    orch = RefreshOrchestrator(
        space_id="space",
        prior_status={"git_commit_hash": "old", **prior_status},
        kb_manager=MagicMock(),
        vectors_client=MagicMock(),
        codekb_service=MagicMock(),
        git_ops=git_ops,
    )
    orch._clone_dir = Path("/clone")
    orch._new_commit_hash = "new"
    orch._step_refresh_diff()
    return orch


def test_applies_patterns_recorded_at_creation():
    orch = _run_diff({"exclude_patterns": ["node_modules", ".claude/"]})
    assert [fc.path for fc in orch._file_changes] == ["src/app.py", "tests/test_app.py"]


def test_historical_space_uses_legacy_default_patterns():
    orch = _run_diff({})
    # The legacy list excludes node_modules and test*, but not .claude/.
    assert [fc.path for fc in orch._file_changes] == ["src/app.py", ".claude/notes.py"]


def test_recorded_empty_patterns_exclude_nothing():
    orch = _run_diff({"exclude_patterns": []})
    assert [fc.path for fc in orch._file_changes] == [fc.path for fc in CHANGES]


def test_counts_reflect_filtered_changes():
    orch = _run_diff({"exclude_patterns": ["node_modules", ".claude/"]})
    completed = orch.codekb_service._update_pipeline_status.call_args_list[-1]
    counts = completed.kwargs["extra"]["refresh_diff"]
    assert (counts["added_files"], counts["modified_files"], counts["removed_files"]) == (1, 0, 1)


def _run_diff_in(clone_dir: Path, prior_status: dict) -> RefreshOrchestrator:
    git_ops = MagicMock()
    git_ops.diff_name_status.return_value = [
        FileChange("generated/api.py", ChangeType.ADDED),
        FileChange("generated/keep.py", ChangeType.ADDED),
        FileChange("src/app.py", ChangeType.ADDED),
    ]
    orch = RefreshOrchestrator(
        space_id="space",
        prior_status={"git_commit_hash": "old", "exclude_patterns": [], **prior_status},
        kb_manager=MagicMock(),
        vectors_client=MagicMock(),
        codekb_service=MagicMock(),
        git_ops=git_ops,
    )
    orch._clone_dir = clone_dir
    orch._new_commit_hash = "new"
    orch._step_refresh_diff()
    return orch


def test_refresh_applies_codekbignore(tmp_path):
    (tmp_path / ".codekbignore").write_text("generated/\n!generated/keep.py\n")

    orch = _run_diff_in(tmp_path, {})

    assert [fc.path for fc in orch._file_changes] == ["generated/keep.py", "src/app.py"]


def test_refresh_reads_new_codekbignore_each_run(tmp_path):
    first = _run_diff_in(tmp_path, {})
    (tmp_path / ".codekbignore").write_text("generated/\n")
    second = _run_diff_in(tmp_path, {})

    assert len(first._file_changes) == 3
    assert [fc.path for fc in second._file_changes] == ["src/app.py"]


def test_refresh_applies_recorded_space_patterns_after_the_repository_file(tmp_path):
    (tmp_path / ".codekbignore").write_text("generated/\n")

    orch = _run_diff_in(tmp_path, {"space_ignore_patterns": ["!generated/api.py"]})

    assert [fc.path for fc in orch._file_changes] == ["generated/api.py", "src/app.py"]


def test_refresh_records_what_the_codekbignore_contributed(tmp_path):
    (tmp_path / ".codekbignore").write_text("generated/\n[bad]\n")
    orch = _run_diff_in(tmp_path, {})
    orch._prior_kb = MagicMock(components=[])
    orch._refresh_plan = MagicMock()
    orch._vector_count = MagicMock(return_value=0)
    orch._language_set_record_fields = MagicMock(return_value={})
    orch.kb_manager._commit_staging_kb.return_value = MagicMock(success=True)

    orch._step_commit_kb()

    completed = orch.codekb_service._update_pipeline_status.call_args_list[-1]
    extra = completed.kwargs["extra"]
    assert extra["repository_ignore_patterns"] == ["generated/"]
    assert [error["line"] for error in extra["ignore_file_errors"]] == [2]


def test_changed_symlink_not_opened_by_refresh(tmp_path):
    """An added link is dropped; a file that became one has its components removed."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n")
    (tmp_path / "generated").mkdir()
    os.symlink("/etc/hosts", tmp_path / "generated" / "api.py")
    os.symlink("/etc/hosts", tmp_path / "generated" / "keep.py")

    orch = _run_diff_in(tmp_path, {})
    assert [(fc.path, fc.change_type) for fc in orch._file_changes] == [
        ("src/app.py", ChangeType.ADDED)
    ]

    orch.git_ops.diff_name_status.return_value = [
        FileChange("generated/api.py", ChangeType.MODIFIED),
        FileChange("generated/gone.py", ChangeType.REMOVED),
    ]
    orch._step_refresh_diff()
    assert [(fc.path, fc.change_type) for fc in orch._file_changes] == [
        ("generated/api.py", ChangeType.REMOVED),
        ("generated/gone.py", ChangeType.REMOVED),
    ]
