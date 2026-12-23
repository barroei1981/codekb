"""Mainframe member recognition and the deployment language path patterns (FR-44)."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.analysis.orchestrator import AnalysisOrchestrator
from src.analysis.refresh_orchestrator import RefreshOrchestrator
from src.core.config import get_config, get_config_manager
from src.core.file_utils import FileScanner
from src.core.language_patterns import (
    LanguagePatternError,
    compile_language_patterns,
    known_languages,
    validate_deployment_language_patterns,
    validate_language_patterns,
)
from src.core.logging_utils import ConfigurationError
from src.core.models import KnowledgeBase
from src.persistence.knowledge_base_manager import KnowledgeBaseManager
from src.service.codekb_service import CodeKBService
from test.cobol_support import require_cobol_grammar

COBOL_PATTERN = {"pattern": "COBOL.SRC/*", "language": "cobol"}


def _write(root: Path, relative: str, text: str = "x\n") -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _scanner(root: Path, entries: list[dict[str, str]], available: set[str]) -> FileScanner:
    scanner = FileScanner(exclude_patterns=[])
    scanner.set_available_languages(available)
    scanner.set_language_patterns(compile_language_patterns(entries, known_languages()), root)
    return scanner


def _names(paths: list[Path], root: Path) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in paths)


@pytest.fixture
def deployment_patterns(monkeypatch):
    def configure(value):
        analysis = get_config_manager()._config["analysis"]
        monkeypatch.setitem(analysis, "language_path_patterns", value)

    return configure


def test_mainframe_extensions_counted_as_skipped(tmp_path):
    for name in ["a.cbl", "b.cpy", "c.rpgle", "d.pli", "e.asm", "f.rexx", "g.nsp", "h.bms"]:
        _write(tmp_path, name)
    _write(tmp_path, "i.mlc")
    scanner = _scanner(tmp_path, [], {"python"})

    assert scanner.scan_directory(tmp_path) == []
    assert scanner.skipped_files == {
        "cobol": 2,
        "rpg": 1,
        "pl-i": 1,
        "assembler": 1,
        "rexx": 1,
        "natural": 1,
        "bms": 1,
        "hlasm": 1,
    }


@pytest.mark.parametrize(
    "available, analysed, skipped",
    [({"python"}, [], {"cobol": 1}), ({"cobol"}, ["COBOL.SRC/PAYCALC"], {})],
)
def test_extensionless_members_mapped_by_pattern(tmp_path, available, analysed, skipped):
    _write(tmp_path, "COBOL.SRC/PAYCALC")
    _write(tmp_path, "OTHER/PAYCALC")
    scanner = _scanner(tmp_path, [COBOL_PATTERN], available)

    assert _names(scanner.scan_directory(tmp_path), tmp_path) == analysed
    assert scanner.skipped_files == skipped


def test_asm_defaults_to_assembler_and_pattern_maps_hlasm(tmp_path):
    _write(tmp_path, "x86/boot.asm")
    _write(tmp_path, "zos/PAYROLL.asm")
    scanner = _scanner(tmp_path, [{"pattern": "zos/*", "language": "hlasm"}], {"python"})

    scanner.scan_directory(tmp_path)

    assert scanner.skipped_files == {"assembler": 1, "hlasm": 1}


def test_first_match_wins(tmp_path):
    member = _write(tmp_path, "SRC/PAYCALC")
    entries = [{"pattern": "SRC/*", "language": "rexx"}, {"pattern": "PAY*", "language": "cobol"}]

    assert _scanner(tmp_path, entries, {"cobol"}).detect_language(member) == "rexx"


def test_pattern_wins_over_the_extension(tmp_path):
    member = _write(tmp_path, "COBOL.SRC/legacy.py")

    assert _scanner(tmp_path, [COBOL_PATTERN], {"cobol"}).detect_language(member) == "cobol"


def test_unsupported_language_from_a_pattern_is_not_analysed_without_parser_list(tmp_path):
    _write(tmp_path, "REXX/RUN")
    scanner = FileScanner(exclude_patterns=[])
    scanner.set_language_patterns(
        compile_language_patterns([{"pattern": "REXX/*", "language": "rexx"}], known_languages()),
        tmp_path,
    )

    assert scanner.scan_directory(tmp_path) == []
    assert scanner.skipped_files == {"rexx": 1}


@pytest.mark.parametrize(
    "entry, reason",
    [
        ({"pattern": " ", "language": "cobol"}, "empty"),
        ({"language": "cobol"}, "empty"),
        ("COBOL.SRC/*", "empty"),
        ({"pattern": "a" * 513, "language": "cobol"}, "too_long"),
        ({"pattern": "!COBOL.SRC/*", "language": "cobol"}, "negation_not_allowed"),
        ({"pattern": "src/[ab]", "language": "cobol"}, "invalid_glob"),
        ({"pattern": "../x", "language": "cobol"}, "invalid_glob"),
        ({"pattern": "/", "language": "cobol"}, "invalid_glob"),
        ({"pattern": "x/*", "language": "fortran"}, "unknown_language"),
    ],
)
def test_invalid_patterns_refused_with_index_and_reason(entry, reason):
    errors = validate_language_patterns([COBOL_PATTERN, entry], known_languages())

    assert [(error.index, error.reason) for error in errors] == [(1, reason)]
    with pytest.raises(LanguagePatternError):
        compile_language_patterns([COBOL_PATTERN, entry], known_languages())


def test_at_most_200_patterns():
    errors = validate_language_patterns([COBOL_PATTERN] * 201, known_languages())

    assert [(error.index, error.reason) for error in errors] == [(200, "too_many")]


@pytest.mark.parametrize(
    "value",
    [
        [{"pattern": "!x", "language": "cobol"}],
        "not json",
        '{"pattern": "x"}',
    ],
)
def test_startup_refuses_invalid_deployment_patterns(deployment_patterns, value):
    deployment_patterns(value)

    with pytest.raises(ConfigurationError):
        validate_deployment_language_patterns()


def test_startup_accepts_the_environment_variables_json(deployment_patterns):
    deployment_patterns('[{"pattern": "COBOL.SRC/*", "language": "cobol"}]')

    validate_deployment_language_patterns()


def test_environment_variable_sets_the_patterns():
    from src.core.config import ConfigurationManager

    assert (
        ConfigurationManager._ENV_OVERRIDES["CODEKB_ANALYSIS_LANGUAGE_PATH_PATTERNS"]
        == "analysis.language_path_patterns"
    )
    assert get_config("analysis.language_path_patterns") == []


def test_first_analysis_applies_the_deployment_patterns(tmp_path, deployment_patterns):
    deployment_patterns([{"pattern": "REXX.SRC/*", "language": "rexx"}])
    _write(tmp_path, "REXX.SRC/RUN")
    _write(tmp_path, "app/main.py", "def main():\n    pass\n")

    context = AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(tmp_path, "rexx-space")

    assert context.knowledge_base.analysis_metadata["skipped_files"] == {"rexx": 1}


def _finalized_status(space_id: str) -> dict:
    service = CodeKBService.instance()
    knowledge_base = KnowledgeBase(space_id=space_id, source_directory="/tmp/new")
    context = SimpleNamespace(knowledge_base=knowledge_base, statistics={}, ignore_status={})
    service._finalize_pipeline(space_id, context, False, None, {})
    return service._read_status(space_id)


def test_creation_records_the_deployment_patterns(deployment_patterns):
    deployment_patterns([COBOL_PATTERN])

    assert _finalized_status("patterned")["language_path_patterns"] == [COBOL_PATTERN]


def test_creation_without_patterns_adds_no_field():
    assert "language_path_patterns" not in _finalized_status("plain")


def _refresh(clone_dir: Path, prior_status: dict) -> RefreshOrchestrator:
    orchestrator = RefreshOrchestrator(
        space_id="space",
        prior_status={"git_commit_hash": "old", **prior_status},
        kb_manager=MagicMock(),
        vectors_client=MagicMock(),
        codekb_service=MagicMock(),
        git_ops=MagicMock(),
    )
    orchestrator._clone_dir = clone_dir
    return orchestrator


@pytest.mark.parametrize(
    "prior_status, skipped",
    [({"language_path_patterns": [COBOL_PATTERN]}, {"cobol": 1}), ({}, {})],
)
def test_recorded_patterns_used_by_refresh(tmp_path, deployment_patterns, prior_status, skipped):
    deployment_patterns([{"pattern": "COBOL.SRC/*", "language": "rexx"}])
    _write(tmp_path, "COBOL.SRC/PAYCALC")
    scanner = _refresh(tmp_path, prior_status)._space_scanner({"python"})

    scanner.scan_directory(tmp_path)

    assert scanner.skipped_files == skipped


def test_refresh_parses_a_member_mapped_by_a_recorded_pattern(tmp_path):
    from src.core.models import ChangeType, FileChange

    require_cobol_grammar()
    source = (Path(__file__).parent / "fixtures" / "parser_test_cobol_fixed.cbl").read_text()
    _write(tmp_path, "COBOL.SRC/PAYCALC", source)
    orchestrator = _refresh(tmp_path, {"language_path_patterns": [COBOL_PATTERN]})
    orchestrator._file_changes = [FileChange("COBOL.SRC/PAYCALC", ChangeType.ADDED)]

    orchestrator._step_parse_changed()

    assert {component.language for component in orchestrator._parsed_components} == {"cobol"}
