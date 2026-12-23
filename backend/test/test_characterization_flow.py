"""Characterization of FlowAnalyzer (IFACE-20): the flows it finds per language, and its surface.

Each case parses the language's ``parser_test_*`` fixtures with the registered parsers, builds the
call graph and compares the edges, reverse edges, call depths, traced flows, dependency analyses and
inferred parameter types with a golden under ``fixtures/characterization/flow/``. The goldens are the
contract the planned split of ``flow_analyzer.py`` must keep, so nothing here patches a name inside
``src.flow.flow_analyzer``.

The goldens pin the call graph of every callable and the dependency analysis of every component that
takes part in a call; the flow traces cover the three deepest callers of each language, plus the first
of them cut at depth one.
"""

import pytest

from src.core.interfaces import IFlowAnalyzer
from src.flow.flow_analyzer import FlowAnalyzer
from test.characterization import FIXTURES_DIR, assert_matches_golden
from test.flow_characterization_support import (
    LANGUAGE_FIXTURES,
    build_flow_analyzer,
    describe_flows,
    describe_surface,
)

GOLDEN_MODULE = "flow"


@pytest.mark.parametrize("language", sorted(LANGUAGE_FIXTURES))
def test_flows_match_golden(tmp_path, language):
    analyzer, _ = build_flow_analyzer(tmp_path, language)

    assert_matches_golden(GOLDEN_MODULE, language, describe_flows(analyzer, language))


@pytest.mark.parametrize("language", sorted(LANGUAGE_FIXTURES))
def test_handed_over_trees_give_the_same_graph(tmp_path, language):
    uncached, _ = build_flow_analyzer(tmp_path / "uncached", language)
    cached, handed_over = build_flow_analyzer(tmp_path / "cached", language, use_tree_cache=True)

    assert handed_over > 0
    assert cached._call_graph == uncached._call_graph
    assert cached._inferred_param_types == uncached._inferred_param_types
    assert cached._dart_inferred_named_param_types == uncached._dart_inferred_named_param_types


@pytest.mark.parametrize("language", sorted(LANGUAGE_FIXTURES))
def test_build_call_graph_returns_the_callee_ids_of_the_stored_graph(tmp_path, language):
    analyzer, _ = build_flow_analyzer(tmp_path, language)

    returned = analyzer.build_call_graph(list(analyzer._component_repository.get_all_components()))

    assert returned == {
        caller: [callee for callee, _ in calls] for caller, calls in analyzer._call_graph.items()
    }
    assert analyzer._file_cache == {}


def test_every_parser_fixture_belongs_to_a_language_case():
    pinned = {name for names in LANGUAGE_FIXTURES.values() for name in names}
    on_disk = {path.name for path in FIXTURES_DIR.glob("parser_test_*")}

    assert on_disk == pinned


def test_flowanalyzer_surface_matches_golden():
    assert_matches_golden(GOLDEN_MODULE, "surface", describe_surface())


def test_flowanalyzer_is_the_iflowanalyzer_implementation():
    assert issubclass(FlowAnalyzer, IFlowAnalyzer)
    assert not FlowAnalyzer.__abstractmethods__
