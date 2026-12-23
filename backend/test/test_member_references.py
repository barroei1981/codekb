"""The member resolver: resolved, unresolved and ambiguous records and their edges (FR-41, FR-42)."""

from pathlib import Path

from src.core.models import Component, ComponentAttributes, ComponentType
from src.flow.member_references import (
    PROVIDERS,
    MemberReference,
    NamespaceProvider,
    apply_member_references,
    link_member_references,
)


def _component(component_id: str, path: str, decorator: str) -> Component:
    return Component(
        id=component_id,
        type=ComponentType.FUNCTION,
        file_path=Path(path),
        line_number=1,
        end_line_number=9,
        language="cobol",
        attributes=ComponentAttributes(decorators=[decorator]),
    )


def _copy(source: Component, name: str, line: int = 2, **detail) -> MemberReference:
    return MemberReference(source.id, "copy", name, line, str(source.file_path), detail or None)


PROGRAM = _component("s::a.PAYCALC", "src/PAYCALC.cbl", "program")
CUSTREC = _component("s::b.CUSTREC", "copy/CUSTREC.cpy", "copybook")


def _apply(components, references, call_graph=None):
    graph = {} if call_graph is None else call_graph
    records, counts = apply_member_references(components, graph, references, PROVIDERS)
    return records, counts, graph


def test_one_candidate_resolved_and_one_edge():
    references = [_copy(PROGRAM, "CUSTREC"), _copy(PROGRAM, "CUSTREC", line=5)]

    records, counts, graph = _apply([PROGRAM, CUSTREC], references)

    assert [(record["status"], record["target_ids"]) for record in records] == [
        ("resolved", [CUSTREC.id])
    ] * 2
    assert graph == {PROGRAM.id: [(CUSTREC.id, 2)]}
    assert counts == {}


def test_no_candidate_unresolved_not_in_space_counted():
    records, counts, graph = _apply([PROGRAM], [_copy(PROGRAM, "MISSING")])

    assert records == [
        {
            "source_id": PROGRAM.id,
            "kind": "copy",
            "target_name": "MISSING",
            "line": 2,
            "status": "unresolved",
            "target_ids": [],
            "reason": "not_in_space",
            "detail": None,
        }
    ]
    assert counts == {"copy": {"unresolved": 1, "ambiguous": 0}}
    assert graph == {}


def test_two_candidates_ambiguous_no_edge():
    other = _component("s::c.CUSTREC", "other/CUSTREC.cpy", "copybook")

    records, counts, graph = _apply([PROGRAM, CUSTREC, other], [_copy(PROGRAM, "CUSTREC")])

    assert (records[0]["status"], records[0]["target_ids"]) == ("ambiguous", [CUSTREC.id, other.id])
    assert counts == {"copy": {"unresolved": 0, "ambiguous": 1}}
    assert graph == {}


def test_library_folder_preference():
    common = _component("s::c.DATEUTIL", "COMMONLIB/DATEUTIL.cpy", "copybook")
    other = _component("s::d.DATEUTIL", "OTHER/DATEUTIL.cpy", "copybook")

    records, _, _ = _apply(
        [PROGRAM, common, other], [_copy(PROGRAM, "DATEUTIL", library="commonlib")]
    )

    assert records[0]["target_ids"] == [common.id]


def test_parser_reasons_pass_through():
    reference = _copy(PROGRAM, "", unresolved_reason="symbolic", as_written="&P")

    records, _, _ = _apply([PROGRAM, CUSTREC], [reference])

    assert (records[0]["status"], records[0]["reason"]) == ("unresolved", "symbolic")


def test_two_keys_of_one_component_are_one_candidate():
    providers = [NamespaceProvider("copybook", "copybook", lambda _: ("CUSTREC", "CUSTREC"), False)]
    graph: dict = {}

    records, _ = apply_member_references(
        [PROGRAM, CUSTREC], graph, [_copy(PROGRAM, "CUSTREC")], providers
    )

    assert records[0]["status"] == "resolved"


def test_an_existing_edge_is_not_repeated():
    graph = {PROGRAM.id: [(CUSTREC.id, 7)]}

    _apply([PROGRAM, CUSTREC], [_copy(PROGRAM, "CUSTREC")], graph)

    assert graph == {PROGRAM.id: [(CUSTREC.id, 7)]}


def test_deterministic_order():
    references = [_copy(PROGRAM, "Z", line=4), _copy(PROGRAM, "A", line=3)]

    records, _, _ = _apply([PROGRAM], references)

    assert [record["line"] for record in records] == [3, 4]


def test_no_member_references_leaves_metadata_and_graph_unchanged():
    metadata: dict = {"files_analyzed": 1}
    graph: dict = {}

    link_member_references(metadata, [PROGRAM], graph, [])

    assert metadata == {"files_analyzed": 1}
    assert graph == {}


def test_metadata_of_an_earlier_run_is_replaced():
    metadata: dict = {"member_references": [{}], "member_reference_counts": {"copy": {}}}

    link_member_references(metadata, [PROGRAM], {}, [])

    assert metadata == {}
