"""COBOL copybooks: recognised by content and indexed as copybook, record and field components."""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import ComponentType
from src.core.tree_sitter_wrapper import TreeSitterWrapper
from src.parsers.cobol_copybook import is_copybook
from test.cobol_support import require_cobol_grammar

FIXTURES = Path(__file__).parent / "fixtures" / "cobol"


@pytest.fixture(autouse=True)
def cobol_grammar():
    require_cobol_grammar()


def _analyze(tmp_path: Path, *names: str):
    for name in names:
        (tmp_path / name).write_bytes((FIXTURES / name).read_bytes())
    return CodeAnalyzer(ComponentCatalog(), exclude_patterns=[]).analyze_directory(
        tmp_path, "space"
    )


def _by_name(knowledge_base) -> dict:
    return {component.id.split(">.", 1)[1]: component for component in knowledge_base.components}


@pytest.mark.parametrize(
    "source, copybook",
    [
        (b"       01  REC.\n", True),
        (b"      * IDENTIFICATION DIVISION.\n       01  REC.\n", True),
        (b"       *> ID DIVISION.\n       01  REC.\n", True),
        (b"       identification   division.\n", False),
        (b"000100 ID DIVISION.\n", False),
        (b"IDENTIFICATION DIVISION.\n", False),
    ],
)
def test_recognised_by_the_missing_identification_division(source, copybook):
    assert is_copybook(source) is copybook


def test_custrec_record_fields_levels_pic_occurs_redefines(tmp_path):
    components = _by_name(_analyze(tmp_path, "CUSTREC.cpy"))
    record = components["CUSTREC.CUSTOMER-RECORD"]

    assert components["CUSTREC"].type is ComponentType.FUNCTION
    assert components["CUSTREC"].attributes.decorators == ["copybook"]
    assert (components["CUSTREC"].line_number, components["CUSTREC"].end_line_number) == (1, 14)
    assert record.type is ComponentType.CLASS
    assert record.end_line_number == 13
    assert record.attributes.signature == "01 CUSTOMER-RECORD 66 CUST-KEY RENAMES CUST-ID"
    signatures = {name: c.attributes.signature for name, c in components.items()}
    prefix = "CUSTREC.CUSTOMER-RECORD."
    assert signatures[f"{prefix}CUST-ID"] == "05 CUST-ID PIC 9(8)"
    assert signatures[f"{prefix}CUST-NAME.CUST-FIRST"] == "10 CUST-FIRST PIC X(20)"
    assert signatures[f"{prefix}CUST-BALANCES"] == (
        "05 CUST-BALANCES PIC S9(7)V99 OCCURS 12 TIMES"
    )
    assert signatures[f"{prefix}CUST-ID-ALPHA"] == (
        "05 CUST-ID-ALPHA PIC X REDEFINES CUST-STATUS"
    )
    assert components["CUSTREC.CUST-COUNT"].type is ComponentType.VARIABLE


def test_level_88_constant_child(tmp_path):
    condition = _by_name(_analyze(tmp_path, "CUSTREC.cpy"))[
        "CUSTREC.CUSTOMER-RECORD.CUST-STATUS.CUST-ACTIVE"
    ]

    assert condition.type is ComponentType.CONSTANT
    assert condition.attributes.signature == "88 CUST-ACTIVE VALUE 'A'"


def test_filler_ordinals(tmp_path):
    names = _by_name(_analyze(tmp_path, "CUSTREC.cpy"))

    assert "CUSTREC.CUSTOMER-RECORD.FILLER#1" in names
    assert "CUSTREC.CUSTOMER-RECORD.FILLER#2" in names


def test_line_numbers_are_file_lines_not_wrapped_lines(tmp_path):
    components = _by_name(_analyze(tmp_path, "CUSTREC.cpy"))

    assert components["CUSTREC.CUSTOMER-RECORD"].line_number == 2
    assert components["CUSTREC.CUST-COUNT"].line_number == 14


def test_procedure_only_copybook_listed_without_error(tmp_path):
    knowledge_base = _analyze(tmp_path, "PROCFRAG.cpy")

    assert list(_by_name(knowledge_base)) == ["PROCFRAG"]
    assert knowledge_base.analysis_metadata["analysis_errors"] == []
    assert knowledge_base.analysis_metadata["parse_failure_summary"]["files_with_defects"] == 0


def test_cpy_with_identification_division_is_program(tmp_path):
    components = _by_name(_analyze(tmp_path, "PROGINCPY.cpy"))

    assert components["PROGCPY"].attributes.decorators == ["program"]


@pytest.mark.parametrize(
    "name, source",
    [
        ("FREEREC.cpy", (FIXTURES / "FREEREC.cpy").read_bytes()),
        ("BROKEN.cpy", b"       01  REC.\n           05  ((( PIC.\n"),
    ],
)
def test_unparseable_copybook_keeps_component_and_diagnostics(tmp_path, name, source):
    (tmp_path / name).write_bytes(source)

    knowledge_base = CodeAnalyzer(ComponentCatalog(), exclude_patterns=[]).analyze_directory(
        tmp_path, "space"
    )

    assert list(_by_name(knowledge_base)) == [name.split(".")[0]]
    result = TreeSitterWrapper().parse_file(tmp_path / name, "cobol")
    lines = source.count(b"\n")
    assert result.diagnostics
    assert all(1 <= diagnostic.line <= lines for diagnostic in result.diagnostics)
    assert knowledge_base.analysis_metadata["parse_failure_summary"]["files_with_defects"] == 1
