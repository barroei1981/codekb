"""CloudFormation templates: recognised by content, parsed without AWS, never executed."""

import json
from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.content_detection import looks_like_cloudformation
from src.core.file_utils import FileScanner
from src.core.models import ComponentType
from src.flow.flow_analyzer import FlowAnalyzer
from src.parsers.cloudformation_parser import CloudFormationParser

FIXTURES = Path(__file__).parent / "fixtures"
YAML_TEMPLATE = "parser_test_cloudformation.yaml"
JSON_TEMPLATE = "parser_test_cloudformation.json"


def _analyze(root: Path):
    catalog = ComponentCatalog()
    knowledge_base = CodeAnalyzer(catalog, exclude_patterns=[]).analyze_directory(root, "space")
    edges = FlowAnalyzer(catalog).build_call_graph(knowledge_base.components)
    components = {c.id.split(">.", 1)[1]: c for c in knowledge_base.components}
    short_edges = {
        (caller.split(">.", 1)[1], callee.split(">.", 1)[1])
        for caller, callees in edges.items()
        for callee in callees
    }
    return components, short_edges, knowledge_base


def _copy(tmp_path: Path, name: str) -> Path:
    (tmp_path / name).write_bytes((FIXTURES / name).read_bytes())
    return tmp_path


def test_yaml_getatt_edge(tmp_path):
    components, edges, _ = _analyze(_copy(tmp_path, YAML_TEMPLATE))
    function = components["Function"]
    assert function.type == ComponentType.FUNCTION
    assert function.language == "cloudformation"
    assert function.attributes.signature == "Function: AWS::Serverless::Function"
    assert components["Stage"].type == ComponentType.VARIABLE
    assert components["RoleArn"].type == ComponentType.FUNCTION
    assert ("Function", "Role") in edges
    assert ("RoleArn", "Role") in edges
    lines = (FIXTURES / YAML_TEMPLATE).read_text().split("\n")
    assert lines[function.line_number - 1] == "  Function:"
    assert lines[function.end_line_number - 1].strip().startswith("TABLE_ARN:")


def test_sub_and_depends_on_edges(tmp_path):
    edges = _analyze(_copy(tmp_path, YAML_TEMPLATE))[1]
    assert edges == {
        ("Function", "Role"),
        ("Function", "Table"),
        ("Function", "Stage"),
        ("Table", "Stage"),
        ("RoleArn", "Role"),
    }


def test_json_same_structure(tmp_path):
    components, edges, _ = _analyze(_copy(tmp_path, JSON_TEMPLATE))
    assert {name: c.type for name, c in components.items()} == {
        "Stage": ComponentType.VARIABLE,
        "Role": ComponentType.FUNCTION,
        "Function": ComponentType.FUNCTION,
        "RoleArn": ComponentType.FUNCTION,
    }
    assert edges == {("Function", "Role"), ("Function", "Stage"), ("RoleArn", "Role")}


def test_tab_indented_and_minified_json_are_parsed(tmp_path):
    document = json.loads((FIXTURES / JSON_TEMPLATE).read_text())
    (tmp_path / "tabs.json").write_text(json.dumps(document, indent="\t"))
    (tmp_path / "min.json").write_text(json.dumps(document, separators=(",", ":")))
    knowledge_base = _analyze_components_only(tmp_path)
    assert len(knowledge_base.components) == 8


def _analyze_components_only(root: Path):
    return CodeAnalyzer(ComponentCatalog(), exclude_patterns=[]).analyze_directory(root, "space")


def test_plain_yaml_not_a_template(tmp_path):
    _copy(tmp_path, "not_a_template.yaml")
    (tmp_path / "package.json").write_text('{"dependencies": {"AWS::fake": "1"}}')
    scanner = FileScanner(exclude_patterns=[])
    assert scanner.detect_language(tmp_path / "not_a_template.yaml") is None
    assert scanner.detect_language(tmp_path / "package.json") is None
    assert scanner.scan_directory(tmp_path) == []
    assert scanner.skipped_files == {}


@pytest.mark.parametrize(
    "head,expected",
    [
        (b"AWSTemplateFormatVersion: '2010-09-09'\n", True),
        (b"Resources:\n  A:\n    Type: AWS::SNS::Topic\n", True),
        (b'{"Resources": {"A": {"Type": "AWS::SNS::Topic"}}}', True),
        (b"Resources:\n  A:\n    Type: AWS::SNS::Topic\n    Properties: {unterminated", True),
        (b"service:\n  Resources:\n    A:\n      Type: AWS::SNS::Topic\n", False),
        (b"Resources:\n  A:\n    Properties:\n      Type: AWS::SNS::Topic\n", False),
        (b"Other:\n  A:\n    Type: AWS::SNS::Topic\n", False),
        (b"# AWS::SNS::Topic\nkey: value\n", False),
    ],
)
def test_content_rule(head, expected):
    assert looks_like_cloudformation(Path("template.yaml"), head) is expected


def test_pseudo_parameters_ignored():
    output = CloudFormationParser().parse_source(
        b"Resources:\n  A:\n    Type: AWS::SNS::Topic\n    Properties:\n"
        b"      Name: !Sub '${AWS::Region}-${!Literal}-${Given}'\n"
        b"      Region: !Ref AWS::Region\n      Other: !Sub ['${Given}', {Given: x}]\n",
        Path("t.yaml"),
    )
    assert [(r.target, r.kind) for r in output.references] == [("Given", "sub")]


def test_unsafe_tag_refused(tmp_path):
    marker = tmp_path / "executed"
    output = CloudFormationParser().parse_source(
        f"Resources:\n  A: !!python/object/apply:os.system ['touch {marker}']\n".encode(),
        Path("t.yaml"),
    )
    assert output.components == []
    assert "unsupported tag" in output.parse_errors[0]
    assert not marker.exists()


def test_alias_bomb_bounded():
    levels = "".join(
        f"  a{level}: &a{level} [{', '.join([f'*a{level - 1}'] * 9)}]\n" for level in range(1, 12)
    )
    source = (
        "Metadata:\n  a0: &a0 [x, x]\n" + levels + "Resources:\n  A:\n"
        "    Type: AWS::SNS::Topic\n    Properties:\n      Value: *a11\n"
    )
    output = CloudFormationParser().parse_source(source.encode(), Path("t.yaml"))
    assert [c.name.split(".")[-1] for c in output.components] == ["A"]


def test_oversized_document_reported(monkeypatch):
    monkeypatch.setattr("src.parsers.cloudformation_parser.MAX_NODES", 5)
    output = CloudFormationParser().parse_source(
        b"Resources:\n  A:\n    Type: AWS::SNS::Topic\n    Properties: [1, 2, 3, 4]\n",
        Path("t.yaml"),
    )
    assert output.components == []
    assert "more than 5 nodes" in output.parse_errors[0]


def test_invalid_template_reported_and_run_continues(tmp_path):
    (tmp_path / "broken.yaml").write_text("Resources:\n  A:\n    Type: AWS::SNS::Topic\n  - [\n")
    (tmp_path / "valid.py").write_text("def g():\n    return 1\n")
    components, _, knowledge_base = _analyze(tmp_path)
    assert list(components) == ["g"]
    assert [e["file"].endswith("broken.yaml") for e in knowledge_base.analysis_metadata["analysis_errors"]] == [True]
