"""The components and references of the JCL fixtures, pinned to a golden file."""

from pathlib import Path

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from test.characterization import assert_matches_golden

FIXTURES = Path(__file__).parent / "fixtures" / "jcl"


def test_jcl_components_match_their_golden(tmp_path):
    for fixture in sorted(FIXTURES.iterdir()):
        (tmp_path / fixture.name).write_bytes(fixture.read_bytes())

    knowledge_base = CodeAnalyzer(ComponentCatalog(), exclude_patterns=[]).analyze_directory(
        tmp_path, "space"
    )

    def short(component_id):
        return component_id.split(">.", 1)[1] if component_id else None

    components = [
        {
            "id": short(component.id),
            "file": component.file_path.name,
            "type": component.type.value,
            "lines": [component.line_number, component.end_line_number],
            "parent": short(component.parent_component),
            "decorators": component.attributes.decorators,
            "signature": component.attributes.signature,
        }
        for component in knowledge_base.components
    ]
    components.sort(key=lambda entry: (entry["file"], entry["lines"][0], entry["id"]))
    assert_matches_golden(".", "jcl_components", {"components": components})
