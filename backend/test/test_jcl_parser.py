"""The JCL reader and the components and member references it yields (FR-34)."""

from pathlib import Path

import pytest

from src.core.models import ComponentType, ParseDiagnosticKind, derive_display_name
from src.parsers.jcl_parser import JclParser
from src.parsers.jcl_reader import parse_operands, read_statements

FIXTURES = Path(__file__).parent / "fixtures" / "jcl"


def _parse(text: str, name: str = "MEMBER.jcl"):
    return JclParser().parse_source(text.encode(), Path(name))


def _fixture(name: str):
    return JclParser().parse_source((FIXTURES / name).read_bytes(), Path(name))


def _named(output, decorator: str) -> list:
    return [c for c in output.components if decorator in c.attributes.decorators]


def _short(component) -> str:
    return component.id.split(".", 1)[1]


def _references(output) -> list[tuple]:
    return [(_short(r.source), r.kind, r.target, r.detail) for r in output.references]


def test_job_and_three_steps_in_order_with_program_and_procedure():
    output = _fixture("PAYJOB.jcl")

    assert [_short(c) for c in _named(output, "jcl_job")] == ["PAYJOB"]
    assert [c.attributes.signature for c in _named(output, "jcl_step")] == [
        "CALC EXEC PGM=PAYCALC",
        "SORT EXEC PROC=SORTPROC",
        "STEP#3 EXEC PGM=IEBGENER",
    ]
    assert all(c.type is ComponentType.FUNCTION for c in _named(output, "jcl_step"))
    assert output.parse_errors == []


def test_instream_proc_component_and_step_reference():
    output = _fixture("INSTREAM.jcl")
    (procedure,) = _named(output, "jcl_proc")

    assert _short(procedure) == "NIGHTLY.LOADP"
    assert (procedure.line_number, procedure.end_line_number) == (2, 4)
    assert ("NIGHTLY.RUNLOAD", "exec_proc", "LOADP", None) in _references(output)
    assert ("NIGHTLY.LOADP.LOAD", "exec_pgm", "PAYLOAD", None) in _references(output)


def test_cataloged_procedure_member():
    output = _fixture("SORTPROC.proc")
    (procedure,) = _named(output, "jcl_proc")

    assert _short(procedure) == "SORTPROC"
    assert [_short(c) for c in _named(output, "jcl_step")] == ["SORTPROC.SORTSTEP"]


def test_dd_signature_shows_dsn_and_disp_as_written():
    output = _fixture("PAYJOB.jcl")
    signatures = {
        _short(c): c.attributes.signature
        for c in output.components
        if c.type is ComponentType.VARIABLE
    }

    assert signatures["PAYJOB.CALC.PAYOUT"] == (
        "PAYOUT DD DSN=PAY.SLIPS,DISP=(NEW,CATLG,DELETE)"
    )
    assert signatures["PAYJOB.STEP#3.SYSIN"] == "SYSIN DD DUMMY"


def test_continuation_joined_and_comment_cards_ignored():
    output = _fixture("CONTJOB.jcl")
    (job,) = _named(output, "jcl_job")

    assert job.attributes.signature == "CONTJOB JOB (ACCT),'CONTINUED',CLASS=A"
    assert [c.attributes.signature for c in output.components][-1] == (
        "OUTDD DD DSN=PAY.YEAR,DISP=(NEW,CATLG)"
    )
    assert output.parse_errors == []


def test_quoted_string_continues_from_column_16():
    first = "//S1       EXEC PGM=A,PARM='".ljust(70) + "X"
    statements, errors = read_statements(first + "\n//             Y'\n")

    assert errors == []
    assert parse_operands(statements[0].operands)[1]["PARM"] == "'" + "".ljust(42) + "XY'"


def test_include_and_jcllib_references():
    output = _fixture("INCLGRP.jcl")

    assert ("INCLGRP", "include", "COMMDDS", None) in _references(output)
    payroll = _fixture("PAYJOB.jcl")
    (job,) = _named(payroll, "jcl_job")
    assert job.attributes.signature.endswith("JCLLIB ORDER=(PAY.PROCLIB,SYS1.PROCLIB)")
    assert (
        "PAYJOB.SORT",
        "exec_proc",
        "SORTPROC",
        {"jcllib": "(PAY.PROCLIB,SYS1.PROCLIB)"},
    ) in _references(payroll)


def test_member_without_job_or_proc_is_an_include_member():
    output = _parse("//STEP1    EXEC PGM=A\n", "commdds.jcl")

    assert [_short(c) for c in output.components] == ["COMMDDS", "COMMDDS.STEP1"]
    assert output.components[0].attributes.decorators == ["jcl_include"]


def test_sequence_columns_ignored():
    card = "//S1       EXEC PGM=PAYCALC,".ljust(72) + "00000100"
    output = _parse(card + "\n//             REGION=0M\n")

    assert _references(output) == [("MEMBER.S1", "exec_pgm", "PAYCALC", None)]
    assert output.parse_errors == []


def test_instream_data_not_parsed_as_statements():
    output = _fixture("INSTREAM.jcl")

    assert [c.attributes.signature.split()[0] for c in _named(output, "jcl_step")] == [
        "LOAD",
        "RUNLOAD",
        "CARDS",
    ]
    assert not any("NOTASTEP" in c.id or "STILL" in c.id for c in output.components)
    assert output.parse_errors == []


def test_dlm_delimiter():
    statements, errors = read_statements(
        "//A DD *,DLM=ZZ\n/*\n//inside\nZZ\n//S EXEC PGM=B\n"
    )

    assert errors == []
    assert [s.operation for s in statements] == ["DD", "EXEC"]


def test_symbolic_resolved_when_single_set():
    output = _parse("//J JOB\n// SET NAME=PAYCALC\n//S EXEC PGM=&NAME.\n")

    assert _references(output) == [("J.S", "exec_pgm", "PAYCALC", None)]


def test_symbolic_unresolved_when_ambiguous():
    output = _parse("//J JOB\n// SET P=A\n// SET P=B\n//S EXEC PGM=&P\n")

    assert _references(output) == [
        ("J.S", "exec_pgm", "", {"unresolved_reason": "symbolic", "as_written": "&P"})
    ]


def test_referback_recorded():
    output = _parse("//J JOB\n//S EXEC PGM=*.LKED.SYSLMOD\n")

    assert _references(output) == [
        ("J.S", "exec_pgm", "", {"unresolved_reason": "referback", "as_written": "*.LKED.SYSLMOD"})
    ]


def test_untrusted_name_rejected():
    parser = JclParser()
    output = parser.parse_source(b"//J JOB\n//S EXEC PGM=pay.calc\n", Path("J.jcl"))

    assert output.references == []
    assert [d.kind for d in parser.drain_parse_diagnostics()] == [
        ParseDiagnosticKind.UNTRUSTED_NAME
    ]


def test_unnamed_step_ordinal():
    output = _parse("//J JOB\n//A EXEC PGM=A\n// EXEC PGM=B\n")

    assert [_short(c) for c in _named(output, "jcl_step")] == ["J.A", "J.STEP#2"]


def test_repeated_step_name_keeps_its_own_dd_statements():
    output = _parse("//J JOB\n//S EXEC PGM=A\n//D DD DUMMY\n//S EXEC PGM=B\n//D DD DUMMY\n")

    steps = [c.id for c in _named(output, "jcl_step")]
    assert len(set(steps)) == 2
    assert [c.parent_component for c in output.components if c.type is ComponentType.VARIABLE] == (
        steps
    )


def test_national_characters_stay_in_the_simple_name():
    output = _parse("//PAY#1 JOB\n//A#B EXEC PGM=P\n//D#@$ DD DUMMY\n// EXEC PGM=Q\n")

    assert [c.get_simple_name() for c in output.components] == ["PAY#1", "A#B", "D#@$", "STEP#2"]
    assert [derive_display_name(c.id, c.language) for c in output.components] == [
        "PAY#1",
        "PAY#1.A#B",
        "PAY#1.A#B.D#@$",
        "PAY#1.STEP#2",
    ]


def test_repeated_step_is_distinct_from_a_step_named_like_its_suffix():
    output = _parse("//J JOB\n//A EXEC PGM=P\n//A#2 EXEC PGM=P\n//A EXEC PGM=P\n")
    steps = _named(output, "jcl_step")

    assert len({step.id for step in steps}) == 3
    assert [step.get_simple_name() for step in steps] == ["A", "A#2", "A"]


def test_procedure_step_override_keeps_its_dot_in_one_id_segment():
    output = _parse("//J JOB\n//CALC EXEC PROC=P\n//LOAD.SYSIN DD DUMMY\n")
    (override,) = [c for c in output.components if c.type is ComponentType.VARIABLE]

    assert override.get_simple_name() == "LOAD.SYSIN"
    assert derive_display_name(override.id, override.language) == "J.CALC.LOAD.SYSIN"
    override.id = f"space::{override.id}"
    assert override.get_simple_name() == "LOAD.SYSIN"


def test_dd_concatenation():
    output = _fixture("INCLGRP.jcl")
    (dd,) = [c for c in output.components if c.type is ComponentType.VARIABLE]

    assert dd.attributes.signature == (
        "SYSLIB DD DSN=PAY.LOADLIB,DISP=SHR + DSN=SYS1.LINKLIB,DISP=SHR"
    )
    assert (dd.line_number, dd.end_line_number) == (5, 6)


def test_lowercase_word_is_not_an_operation():
    statements, _ = read_statements("//S exec PGM=A\n")

    assert [(s.kind, s.operation) for s in statements] == [("unknown", "exec")]
    assert _parse("//S exec PGM=A\n").references == []


@pytest.mark.parametrize(
    "continuation", ["//                       B=2\n", "DATA\n", "//NEXT EXEC PGM=C\n"]
)
def test_bad_continuation_reported_and_reading_resumes(continuation):
    statements, errors = read_statements(
        "//S EXEC PGM=A,\n" + continuation + "//T EXEC PGM=B\n"
    )

    assert errors and errors[0].startswith("line 2:")
    assert statements[-1].name == "T"


def test_member_without_a_statement_is_an_error():
    output = _parse("//* only a comment\n")

    assert output.components == []
    assert output.parse_errors == ["no JCL statement"]
