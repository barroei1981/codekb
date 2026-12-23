"""A parser without a grammar: its components and references reach the catalog and call graph."""

from pathlib import Path

import pytest

from src.catalog.component_catalog import ComponentCatalog
from src.core.models import Component, ComponentAttributes, ComponentType
from src.core.tree_sitter_wrapper import TreeSitterWrapper
from src.flow.flow_analyzer import FlowAnalyzer
from src.parsers.base_parser import SourceReference, TextLanguageParser, TextParseOutput


class _LineParser(TextLanguageParser):
    """One component per ``name: target`` line, referencing the target."""

    def parse_source(self, source_code: bytes, file_path: Path) -> TextParseOutput:
        components, references = [], []
        for number, line in enumerate(source_code.decode().splitlines(), start=1):
            name, _, target = line.partition(":")
            components.append(
                Component(
                    id=self.make_id(file_path, name),
                    type=ComponentType.FUNCTION,
                    file_path=file_path,
                    line_number=number,
                    end_line_number=number,
                    language="stub",
                    attributes=ComponentAttributes(),
                )
            )
            if target:
                references.append(SourceReference(name, target.strip(), number, "ref"))
        return TextParseOutput(components, references, ["one problem"])


@pytest.fixture
def parsed(tmp_path, monkeypatch):
    wrapper = TreeSitterWrapper()
    monkeypatch.setitem(wrapper.parsers, "stub", None)
    monkeypatch.setitem(wrapper.language_parsers, "stub", _LineParser())
    source = tmp_path / "a.stub"
    source.write_text("first: second\nsecond:\nthird: missing\n")
    return wrapper.parse_file(source, "stub")


def test_text_parser_result_has_no_tree(parsed):
    assert parsed.syntax_tree is None
    assert [c.name.split(".")[-1] for c in parsed.components] == ["first", "second", "third"]
    assert parsed.parse_errors == ["one problem"]
    assert parsed.metadata["node_count"] == 0
    assert len(parsed.metadata["references"]) == 2


def test_references_become_edges(parsed):
    catalog = ComponentCatalog()
    for component in parsed.components:
        catalog.add_component(component)

    edges = FlowAnalyzer(catalog).build_call_graph(parsed.components)

    short = {name.split(".")[-1]: [c.split(".")[-1] for c in calls] for name, calls in edges.items()}
    assert short == {"first": ["second"], "second": [], "third": []}
