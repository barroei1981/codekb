"""Tests for reading .codekbignore and feeding the effective ignore set to analysis."""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.analysis.orchestrator import AnalysisOrchestrator
from src.catalog.component_catalog import ComponentCatalog
from src.core.codekb_ignore import (
    ignore_set_for_refresh,
    ignore_set_for_space,
    ignore_status_fields,
    read_codekbignore,
)
from src.core.config import get_config
from src.core.file_utils import LEGACY_DEFAULT_EXCLUDE_PATTERNS
from src.core.path_patterns import PatternError
from src.persistence.knowledge_base_manager import KnowledgeBaseManager


def _write(root: Path, rel: str, text: str = "def f():\n    return 1\n") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _analysed_paths(root: Path, ignore_file_text: str | None) -> set:
    _write(root, "generated/keep.py")
    _write(root, "generated/other.py")
    _write(root, "app/main.py")
    if ignore_file_text is not None:
        (root / ".codekbignore").write_text(ignore_file_text)
    analyzer = CodeAnalyzer(ComponentCatalog(), exclude_patterns=ignore_set_for_space({}, root))
    knowledge_base = analyzer.analyze_directory(root, "space")
    return {c.file_path.relative_to(root).as_posix() for c in knowledge_base.components}


class TestReadCodekbignore:
    def test_missing_file_gives_no_patterns(self, tmp_path):
        assert read_codekbignore(tmp_path) == ([], [])

    def test_valid_lines_and_numbered_errors(self, tmp_path):
        (tmp_path / ".codekbignore").write_text("# note\ngenerated/\n[ab].py\n!generated/keep.py\n")

        lines, errors = read_codekbignore(tmp_path)

        assert lines == ["generated/", "!generated/keep.py"]
        assert [error.line for error in errors] == [3]

    def test_symlink_is_ignored_and_reported(self, tmp_path):
        target = tmp_path / "elsewhere.txt"
        target.write_text("generated/\n")
        (tmp_path / ".codekbignore").symlink_to(target)

        assert read_codekbignore(tmp_path) == ([], [PatternError(line=0, reason="symlink")])

    def test_undecodable_file_is_reported_as_unreadable(self, tmp_path):
        (tmp_path / ".codekbignore").write_bytes(b"\xff\xfe generated/\n")

        assert read_codekbignore(tmp_path) == ([], [PatternError(line=0, reason="unreadable")])

    def test_oversized_file_truncated_and_reported(self, tmp_path):
        (tmp_path / ".codekbignore").write_text("".join(f"dir{n}/\n" for n in range(1500)))

        lines, errors = read_codekbignore(tmp_path)

        assert len(lines) == 1000
        assert errors == [PatternError(line=0, reason="truncated")]

    def test_file_over_64_kib_is_cut_at_a_line_boundary(self, tmp_path):
        (tmp_path / ".codekbignore").write_text(("x" * 99 + "\n") * 700)

        lines, errors = read_codekbignore(tmp_path)

        assert len(lines) == 655
        assert all(len(line) == 99 for line in lines)
        assert errors == [PatternError(line=0, reason="truncated")]


class TestEffectiveSet:
    def test_deployment_patterns_default_to_the_configured_list(self, tmp_path):
        ignore_set = ignore_set_for_space({}, tmp_path)

        assert ignore_set.deployment == get_config("analysis.exclude_patterns")
        assert ignore_set.repository == []

    def test_recorded_deployment_and_space_patterns_are_used(self, tmp_path):
        (tmp_path / ".codekbignore").write_text("gen/\n")
        status = {"exclude_patterns": ["vendor"], "space_ignore_patterns": ["!gen/keep.py"]}

        ignore_set = ignore_set_for_space(status, tmp_path)

        assert (ignore_set.deployment, ignore_set.repository, ignore_set.space) == (
            ["vendor"],
            ["gen/"],
            ["!gen/keep.py"],
        )

    def test_refresh_of_a_historical_space_uses_the_legacy_list(self, tmp_path):
        assert ignore_set_for_refresh({}, tmp_path).deployment == LEGACY_DEFAULT_EXCLUDE_PATTERNS

    def test_refresh_set_includes_the_clone_codekbignore(self, tmp_path):
        (tmp_path / ".codekbignore").write_text("gen/\n")

        ignore_set = ignore_set_for_refresh({"exclude_patterns": []}, tmp_path)

        assert ignore_set.repository == ["gen/"]

    def test_status_fields_record_lines_and_errors(self, tmp_path):
        (tmp_path / ".codekbignore").write_text("gen/\n[x]\n")

        assert ignore_status_fields(tmp_path, "space") == {
            "repository_ignore_patterns": ["gen/"],
            "ignore_file_errors": [{"line": 2, "reason": "character classes are not supported"}],
        }

    def test_status_fields_are_left_out_for_a_space_without_a_file(self, tmp_path):
        assert ignore_status_fields(tmp_path, "space") == {}

    def test_status_fields_are_cleared_when_the_file_is_removed(self, tmp_path):
        prior_status = {"repository_ignore_patterns": ["gen/"], "ignore_file_errors": []}

        assert ignore_status_fields(tmp_path, "space", prior_status) == {
            "repository_ignore_patterns": [],
            "ignore_file_errors": [],
        }


class TestAnalysisUsesCodekbignore:
    def test_generated_dir_not_parsed_on_analysis(self, tmp_path):
        assert _analysed_paths(tmp_path, "generated/\n") == {"app/main.py"}

    def test_negation_reincludes_a_file_on_analysis(self, tmp_path):
        analysed = _analysed_paths(tmp_path, "generated/\n!generated/keep.py\n")

        assert analysed == {"app/main.py", "generated/keep.py"}

    @pytest.mark.parametrize("ignore_file_text", [None, "", "# only a comment\n"])
    def test_missing_file_equals_today(self, tmp_path, ignore_file_text):
        _write(tmp_path / "plain", "generated/keep.py")
        _write(tmp_path / "plain", "app/main.py")
        today = CodeAnalyzer(ComponentCatalog()).analyze_directory(tmp_path / "plain", "space")
        if ignore_file_text is not None:
            (tmp_path / "plain" / ".codekbignore").write_text(ignore_file_text)

        with_file = CodeAnalyzer(
            ComponentCatalog(), exclude_patterns=ignore_set_for_space({}, tmp_path / "plain")
        ).analyze_directory(tmp_path / "plain", "space")

        assert {c.id for c in with_file.components} == {c.id for c in today.components}
        assert len(today.components) == 2

    def test_orchestrator_applies_the_file_and_reports_it_for_the_status(self, tmp_path):
        _write(tmp_path, "generated/other.py")
        _write(tmp_path, "app/main.py")
        (tmp_path / ".codekbignore").write_text("generated/\n[bad]\n")

        context = AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(
            tmp_path, "ignore-wiring"
        )

        paths = {
            c.file_path.relative_to(tmp_path).as_posix() for c in context.knowledge_base.components
        }
        assert paths == {"app/main.py"}
        assert context.ignore_status["repository_ignore_patterns"] == ["generated/"]
        assert [error["line"] for error in context.ignore_status["ignore_file_errors"]] == [2]
