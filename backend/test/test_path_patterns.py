"""Tests for the ignore-pattern matcher: sources, last-match-wins and '!' negation.

Negation is honoured only in repository (.codekbignore) and space lines; deployment
patterns keep their literal meaning (conflict C-4).
"""

from pathlib import Path

import pytest

from src.core.file_utils import FileScanner
from src.core.path_patterns import (
    IgnorePatternSet,
    PatternError,
    compile_pattern,
    parse_ignore_lines,
)


def _scan(root: Path, ignore_set: IgnorePatternSet) -> set:
    scanner = FileScanner(exclude_patterns=ignore_set)
    scanner.set_available_languages({"python"})
    return {p.relative_to(root).as_posix() for p in scanner.scan_directory(root)}


def _make_tree(root: Path, rel_paths: list) -> None:
    for rel in rel_paths:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n")


def test_negation_reincludes_file_under_excluded_dir(tmp_path):
    _make_tree(
        tmp_path,
        ["generated/keep.py", "generated/other.py", "generated/sub/deep.py", "app/main.py"],
    )
    ignore_set = IgnorePatternSet(deployment=[], repository=["generated/", "!generated/keep.py"])

    assert _scan(tmp_path, ignore_set) == {"generated/keep.py", "app/main.py"}
    assert ignore_set.decide("generated/keep.py", is_dir=False) is False
    assert ignore_set.decide("generated/other.py", is_dir=False) is True


def test_deployment_bang_is_literal():
    ignore_set = IgnorePatternSet(deployment=["generated/", "!generated/keep.py", "!odd.py"])

    assert ignore_set.decide("generated/keep.py", is_dir=False) is True
    assert ignore_set.decide("!odd.py", is_dir=False) is True
    assert ignore_set.decide("odd.py", is_dir=False) is False
    assert ignore_set.prune_directory("generated") is True


def test_last_rule_wins_across_sources():
    deployment_and_repository = IgnorePatternSet(deployment=["*.log"], repository=["!keep.log"])
    with_space = IgnorePatternSet(
        deployment=["*.log"], repository=["!keep.log"], space=["keep.log"]
    )
    space_reincludes = IgnorePatternSet(deployment=[], repository=["*.log"], space=["!a.log"])

    assert deployment_and_repository.decide("keep.log", is_dir=False) is False
    assert with_space.decide("keep.log", is_dir=False) is True
    assert space_reincludes.decide("a.log", is_dir=False) is False
    assert space_reincludes.decide("b.log", is_dir=False) is True


def test_directory_only_rule_ignores_files():
    ignore_set = IgnorePatternSet(deployment=[], repository=["cache/"])

    assert ignore_set.decide("cache", is_dir=False) is False
    assert ignore_set.decide("cache", is_dir=True) is True
    assert ignore_set.decide("cache/file.py", is_dir=False) is True


def test_basename_negation_disables_pruning():
    without_negation = IgnorePatternSet(deployment=["generated/"])
    with_basename_negation = IgnorePatternSet(deployment=["generated/"], repository=["!*.py"])

    assert without_negation.prune_directory("generated") is True
    assert with_basename_negation.prune_directory("generated") is False
    assert with_basename_negation.prune_directory("generated/sub") is False


def test_path_negation_prunes_only_unrelated_directories():
    ignore_set = IgnorePatternSet(
        deployment=["generated/", "vendor/"], repository=["!generated/keep.py"]
    )

    assert ignore_set.prune_directory("vendor") is True
    assert ignore_set.prune_directory("generated") is False
    assert ignore_set.prune_directory("generated/sub") is True


def test_negation_listed_before_the_exclusion_does_not_hold_the_directory_open():
    ignore_set = IgnorePatternSet(deployment=[], repository=["!generated/keep.py", "generated/"])

    assert ignore_set.prune_directory("generated") is True
    assert ignore_set.decide("generated/keep.py", is_dir=False) is True


def test_non_excluded_directory_is_never_pruned():
    assert IgnorePatternSet(deployment=["vendor/"]).prune_directory("src") is False


def test_character_class_rejected_in_repository_source():
    text = "[ab].py\nok/\na/../b\n"

    lines, errors = parse_ignore_lines(text, origin="repository")

    assert lines == ["ok/"]
    assert [error.line for error in errors] == [1, 3]
    assert all(isinstance(error, PatternError) and error.reason for error in errors)


def test_character_class_stays_literal_in_deployment_source():
    rule = compile_pattern("[ab].py", origin="deployment")

    assert rule is not None
    assert rule.regex.match("[ab].py")
    assert not rule.regex.match("a.py")


def test_escape_hash_and_bang():
    lines, errors = parse_ignore_lines(
        "# a comment\n\n\\#hash.py\n\\!bang.py\n!negated.py\n", origin="repository"
    )
    ignore_set = IgnorePatternSet(deployment=[], repository=lines)

    assert errors == []
    assert lines == ["\\#hash.py", "\\!bang.py", "!negated.py"]
    assert ignore_set.decide("#hash.py", is_dir=False) is True
    assert ignore_set.decide("!bang.py", is_dir=False) is True
    assert ignore_set.decide("hash.py", is_dir=False) is False
    assert ignore_set.rules[2].negate is True


def test_overlong_and_empty_lines_are_reported():
    text = "x" * 513 + "\n!\nfine.py\n"

    lines, errors = parse_ignore_lines(text, origin="space")

    assert lines == ["fine.py"]
    assert [error.line for error in errors] == [1, 2]


def test_rules_record_their_origin():
    ignore_set = IgnorePatternSet(deployment=["a"], repository=["b"], space=["c"])

    assert [rule.origin for rule in ignore_set.rules] == ["deployment", "repository", "space"]


@pytest.mark.parametrize("rel_path", ["a/b/c.py", "c.py"])
def test_empty_set_excludes_nothing(rel_path):
    assert IgnorePatternSet(deployment=[]).decide(rel_path, is_dir=False) is False


def test_negating_a_directory_does_not_reinclude_its_files():
    ignore_set = IgnorePatternSet(deployment=["vendor/"], repository=["!vendor/sub/"])

    assert ignore_set.decide("vendor/sub/x.py", is_dir=False) is True
