"""OpenAPI 3 and Swagger 2 documents: one component per document and per operation."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml

from ..core.models import NAME_SEP, Component, ComponentAttributes, ComponentType
from .base_parser import TextLanguageParser, TextParseOutput
from .yaml_document import (
    DocumentRejected,
    compose_document,
    entries,
    last_line,
    value_of,
    walk_nodes,
)

logger = logging.getLogger(__name__)

_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


def _text(node: Any) -> str:
    return node.value if isinstance(node, yaml.ScalarNode) else ""


def _id_name(name: str) -> str:
    """A route holds the characters ids are split on; the signature keeps it as written."""
    # "/" would not survive as one path segment of the component routes.
    return name.replace(NAME_SEP, "_").replace("#", "_").replace("/", "|")


class OpenApiParser(TextLanguageParser):
    """Parses OpenAPI documents."""

    def parse_source(self, source_code: bytes, file_path: Path) -> TextParseOutput:
        try:
            root = compose_document(source_code)
        except (yaml.YAMLError, DocumentRejected, RecursionError, UnicodeDecodeError) as error:
            logger.warning(
                "rejected an OpenAPI document: %s (%s)", file_path, type(error).__name__
            )
            return TextParseOutput([], [], [f"Invalid OpenAPI document: {type(error).__name__}"])

        info = value_of(root, "info")
        title, version = _text(value_of(info, "title")), _text(value_of(info, "version"))
        document = self._component(
            self.make_id(file_path, "openapi"),
            file_path,
            (1, len(source_code.splitlines())),
            " ".join(part for part in ("OpenAPI", title, version) if part),
        )
        components = [document]
        for path_key, path_item in entries(value_of(root, "paths")):
            for method_key, operation in entries(path_item):
                if method_key.value not in _METHODS:
                    continue
                signature = f"{method_key.value.upper()} {path_key.value}"
                line = method_key.start_mark.line + 1
                end = max([line, *(last_line(node) for node in walk_nodes(operation))])
                components.append(
                    self._component(
                        self.make_id(file_path, _id_name(signature)),
                        file_path,
                        (line, end),
                        signature,
                        parent=document.id,
                    )
                )
        return TextParseOutput(components, [], [])

    def _component(
        self,
        component_id: str,
        file_path: Path,
        lines: tuple[int, int],
        signature: str,
        parent: str | None = None,
    ) -> Component:
        return Component(
            id=component_id,
            type=ComponentType.API_SPEC,
            file_path=file_path,
            line_number=lines[0],
            end_line_number=lines[1],
            language="openapi",
            attributes=ComponentAttributes(
                signature=signature, line_count=lines[1] - lines[0] + 1
            ),
            parent_component=parent,
        )
