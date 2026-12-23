"""Design documents and ADRs become a component per file and per section."""

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.parsers.document_parser import DocumentParser

ADR = (
    "# ADR-1 Use `orders`\n"
    "\n"
    "## Context\n"
    "text\n"
    "```\n"
    "## not a heading\n"
    "```\n"
    "## Context\n"
    "more\n"
)


def test_sections_and_ids(tmp_path):
    (tmp_path / "0001.md").write_text(ADR)

    components = DocumentParser().parse_source(ADR.encode(), tmp_path / "0001.md").components

    assert [(c.attributes.signature, c.line_number, c.end_line_number) for c in components] == [
        ("0001", 1, 9),
        ("ADR-1 Use `orders`", 1, 9),
        ("Context", 3, 7),
        ("Context", 8, 9),
    ]
    assert len({c.id for c in components}) == 4
    assert {(c.type.value, c.language, c.attributes.documentation) for c in components} == {
        ("document", "markdown", None)
    }


@pytest.mark.parametrize(
    "path, indexed",
    [
        ("docs/design/a.md", True),
        ("docs/a.md", True),
        ("service/adr/0001.md", True),
        ("ARCHITECTURE.md", True),
        ("README.md", False),
        ("notes/todo.md", False),
    ],
)
def test_only_included_markdown_is_indexed(tmp_path, path, indexed):
    (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / path).write_text("# Title\n")

    knowledge_base = CodeAnalyzer(ComponentCatalog()).analyze_directory(tmp_path, "docs-space")

    assert bool(knowledge_base.components) == indexed
