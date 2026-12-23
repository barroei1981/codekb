"""OpenAPI documents become a component per document and per operation."""

from pathlib import Path

import pytest

from src.core.content_detection import holds_language
from src.core.file_utils import FileScanner
from src.parsers.openapi_parser import OpenApiParser

YAML_SPEC = (
    "openapi: 3.0.3\n"
    "info:\n"
    "  title: Orders\n"
    "  version: '1.2'\n"
    "paths:\n"
    "  /orders/{id}:\n"
    "    parameters: []\n"
    "    get:\n"
    "      summary: One order\n"
    "    delete:\n"
    "      summary: Remove\n"
)
JSON_SPEC = '{\n\t"swagger": "2.0",\n\t"paths": {\n\t\t"/orders": {\n\t\t\t"post": {}\n\t\t}\n\t}\n}\n'


def _parse(tmp_path: Path, name: str, text: str):
    (tmp_path / name).write_text(text)
    return OpenApiParser().parse_source(text.encode(), tmp_path / name)


def _operations(output) -> list[tuple[str, int]]:
    return [(c.attributes.signature, c.line_number) for c in output.components[1:]]


def test_yaml_operations_with_line_numbers(tmp_path):
    output = _parse(tmp_path, "api.yaml", YAML_SPEC)

    assert output.components[0].attributes.signature == "OpenAPI Orders 1.2"
    assert _operations(output) == [("GET /orders/{id}", 8), ("DELETE /orders/{id}", 10)]
    assert {c.type.value for c in output.components} == {"api_spec"}


def test_json_swagger_operations(tmp_path):
    assert _operations(_parse(tmp_path, "api.json", JSON_SPEC)) == [("POST /orders", 5)]


@pytest.mark.parametrize(
    "name, text, expected",
    [
        ("api.yaml", YAML_SPEC, "openapi"),
        ("api.json", JSON_SPEC, "openapi"),
        ("values.yaml", "replicas: 2\nnested:\n  openapi: 3.0.0\n", None),
        ("package.json", '{"name": "x", "version": "2.0"}\n', None),
        (
            "stack.yaml",
            "openapi: 3.0.0\nResources:\n  B:\n    Type: AWS::S3::Bucket\n",
            "cloudformation",
        ),
    ],
    ids=["yaml", "json", "nested_key", "other_json", "template"],
)
def test_a_specification_is_recognised_by_its_content(tmp_path, name, text, expected):
    (tmp_path / name).write_text(text)

    assert FileScanner().detect_language(tmp_path / name) == expected
    assert holds_language("openapi", tmp_path / name) == (expected == "openapi")


def test_safe_loader_refuses_a_python_tag(tmp_path):
    output = _parse(tmp_path, "bad.yaml", "openapi: 3.0.0\nx: !!python/object:os.system {}\n")

    assert output.components == []
    assert output.parse_errors == ["Invalid OpenAPI document: DocumentRejected"]
