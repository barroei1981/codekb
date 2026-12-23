"""COPY statements: the pre-pass, the records they leave and the links to copybooks (FR-42)."""

import json
import shutil
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.analysis.orchestrator import AnalysisOrchestrator
from src.analysis.refresh import phase_state
from src.analysis.refresh_orchestrator import RefreshOrchestrator
from src.core.models import ChangeType, FileChange
from src.core.tree_sitter_wrapper import TreeSitterWrapper
from src.parsers.cobol_copy_prepass import blank_copy_statements, find_copy_statements
from src.persistence.knowledge_base_manager import KnowledgeBaseManager
from test.cobol_support import require_cobol_grammar

FIXTURES = Path(__file__).parent / "fixtures" / "cobol"


@pytest.fixture(autouse=True)
def cobol_grammar():
    require_cobol_grammar()


def _find(source: str, fixed_format: bool = True):
    return find_copy_statements(source.encode(), fixed_format)


def test_replacing_clause_on_record_as_written():
    statements, diagnostics = _find((FIXTURES / "PAYCALC.cbl").read_text())

    assert diagnostics == []
    assert [(s.name, s.library, s.first_line) for s in statements] == [
        ("CUSTREC", None, 5),
        ("CUSTREC", None, 6),
        ("MISSING", None, 8),
        ("DATEUTIL", "COMMONLIB", 9),
        ("PROCFRAG", None, 14),
    ]
    assert statements[1].replacing == "==:PFX:== BY ==WS== ==:SFX.== BY ==X=="
    assert statements[1].last_line == 7


def test_quoted_names():
    (statement,), _ = _find("       COPY 'custrec' IN \"mylib\" SUPPRESS.\n")

    assert (statement.name, statement.library, statement.suppress) == ("CUSTREC", "MYLIB", True)


def test_copy_in_comment_ignored():
    source = "      * COPY A.\n       MOVE 1 TO X. *> COPY B.\n000100 DISPLAY 'COPY C.'.\n"

    assert _find(source) == ([], [])
    assert _find("*> COPY A.\nDISPLAY X *> COPY B.\n", fixed_format=False) == ([], [])


def test_free_format_statement():
    (statement,), _ = _find("COPY CUSTREC.\n", fixed_format=False)

    assert statement.name == "CUSTREC"


@pytest.mark.parametrize(
    "source, message",
    [
        ("       COPY CUSTREC\n", "line 1: COPY statement without a period"),
        ("       COPY BAD_NAME.\n", "line 1: COPY names no valid member"),
    ],
)
def test_unterminated_copy_reported(source, message):
    statements, diagnostics = _find(source)

    assert statements == []
    assert diagnostics == [message]


def test_blanking_preserves_line_numbers(tmp_path):
    source = (FIXTURES / "PAYCALC.cbl").read_bytes()
    statements, _ = find_copy_statements(source, True)

    blanked = blank_copy_statements(source, statements)
    path = tmp_path / "PAYCALC.cbl"
    path.write_bytes(source)
    result = TreeSitterWrapper().parse_file(path, "cobol")

    assert len(blanked) == len(source)
    assert blanked.count(b"\n") == source.count(b"\n")
    assert [(c.id.rsplit(".", 1)[-1], c.line_number) for c in result.components][-1] == (
        "MAIN-PARA",
        11,
    )
    assert result.diagnostics == []


def _analyze(tmp_path: Path, space_id: str):
    return AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(tmp_path, space_id)


def _name(component_id: str) -> str:
    return component_id.split(">.", 1)[1]


def _records(knowledge_base) -> list[tuple]:
    return [
        (
            _name(record["source_id"]),
            record["target_name"],
            record["line"],
            record["status"],
        )
        for record in knowledge_base.analysis_metadata["member_references"]
    ]


@pytest.fixture
def estate(tmp_path) -> Path:
    root = tmp_path / "estate"
    shutil.copytree(FIXTURES, root)
    return root


def test_program_copies_custrec_and_copybook_shows_program(estate):
    context = _analyze(estate, "copy-space")
    by_name = {_name(c.id): c.id for c in context.knowledge_base.components}

    dependents = context.flow_analyzer._reverse_call_graph[by_name["CUSTREC"]]

    assert by_name["PAYCALC"] in dependents
    assert by_name["NESTCOPY"] in dependents


def test_copy_missing_unresolved_and_counted(estate):
    context = _analyze(estate, "missing-space")
    records = _records(context.knowledge_base)

    assert ("PAYCALC", "MISSING", 8, "unresolved") in records
    assert context.statistics["member_references"] == {"copy": {"unresolved": 1, "ambiguous": 0}}
    assert context.statistics["member_reference_problem_count"] == 1


def test_of_library_prefers_folder(estate):
    context = _analyze(estate, "library-space")
    (record,) = [
        r
        for r in context.knowledge_base.analysis_metadata["member_references"]
        if r["target_name"] == "DATEUTIL"
    ]
    (target,) = record["target_ids"]
    paths = {c.id: c.file_path for c in context.knowledge_base.components}

    assert paths[target].parent.name == "COMMONLIB"
    assert record["detail"] == {"library": "COMMONLIB", "replacing": None, "suppress": False}


def test_two_copybooks_same_name_no_library_ambiguous(estate):
    (estate / "MAIN.cbl").write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. MAIN.\n"
        "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n       COPY DATEUTIL.\n"
    )

    context = _analyze(estate, "ambiguous-space")

    assert ("MAIN", "DATEUTIL", 5, "ambiguous") in _records(context.knowledge_base)


def test_nested_copy_from_copybook(estate):
    context = _analyze(estate, "nested-space")

    assert ("NESTCOPY", "CUSTREC", 3, "resolved") in _records(context.knowledge_base)


def test_copy_in_a_paragraph_belongs_to_the_paragraph(estate):
    context = _analyze(estate, "paragraph-space")

    assert ("PAYCALC.MAIN-PARA", "PROCFRAG", 14, "resolved") in _records(context.knowledge_base)


def _refresh_call_graph(clone_dir: Path, prior, changed: list[FileChange]) -> RefreshOrchestrator:
    service = MagicMock()
    orchestrator = RefreshOrchestrator(
        space_id=prior.space_id,
        prior_status={"git_commit_hash": "old"},
        kb_manager=MagicMock(),
        vectors_client=MagicMock(),
        codekb_service=service,
        git_ops=MagicMock(),
    )
    orchestrator._clone_dir = clone_dir
    orchestrator._file_changes = changed
    orchestrator._preloaded_prior_kb = prior
    orchestrator._source_cache_root = lambda: clone_dir
    orchestrator._business_behavior_enabled = False
    orchestrator._step_parse_changed()
    orchestrator._step_merge()
    orchestrator._step_rebuild_call_graph()
    return orchestrator


def test_refresh_adds_copybook_then_resolved(estate):
    """An unchanged program's COPY resolves once the copybook it names arrives."""
    prior = _analyze(estate, "refresh-space").knowledge_base
    (estate / "MISSING.cpy").write_text("       01  LATE-REC           PIC X.\n")

    orchestrator = _refresh_call_graph(
        estate, prior, [FileChange("MISSING.cpy", ChangeType.ADDED)]
    )

    refreshed = orchestrator._prior_kb
    assert ("PAYCALC", "MISSING", 8, "resolved") in _records(refreshed)
    assert "member_reference_counts" in refreshed.analysis_metadata
    assert refreshed.analysis_metadata["member_reference_counts"] == {}


def test_resumed_refresh_restores_references_and_records(estate):
    """What a checkpoint stores brings back the parsed references and the linked records."""
    prior = _analyze(estate, "resume-space").knowledge_base
    ran = _refresh_call_graph(estate, prior, [FileChange("PAYCALC.cbl", ChangeType.MODIFIED)])
    parsed = json.loads(json.dumps(phase_state._CAPTURES["parse_changed"](ran)))
    linked = json.loads(json.dumps(phase_state._CAPTURES["rebuild_call_graph"](ran)))

    resumed = _refresh_call_graph(estate, _analyze(estate, "resume-space").knowledge_base, [])
    resumed._prior_kb.analysis_metadata.pop("member_references")
    phase_state._RESTORES["parse_changed"](resumed, parsed)
    phase_state._RESTORES["rebuild_call_graph"](resumed, linked)

    assert resumed._parsed_member_references == ran._parsed_member_references
    assert resumed._prior_kb.analysis_metadata["member_references"] == (
        ran._prior_kb.analysis_metadata["member_references"]
    )
