"""CloudFormation and SAM templates, in YAML or JSON, read without any AWS service.

Resources and outputs are FUNCTION components, as Terraform blocks are, so the flow analyzer
scans what they reference; parameters are VARIABLE components. The template is composed into a
node graph and walked: nothing is constructed from it, so no tag can run code, and an alias is
visited once rather than expanded.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Iterator, List

import yaml

from ..core.models import Component, ComponentAttributes, ComponentType
from .base_parser import SourceReference, TextLanguageParser, TextParseOutput
from .yaml_document import (
    DocumentRejected,
    compose_document,
    entries,
    last_line,
    value_of,
    walk_nodes,
)

logger = logging.getLogger(__name__)

_PSEUDO_PREFIX = "AWS::"
_SUB_VARIABLE = re.compile(r"\$\{([^!}][^}]*)\}")
_SECTIONS = {
    "Resources": ComponentType.FUNCTION,
    "Outputs": ComponentType.FUNCTION,
    "Parameters": ComponentType.VARIABLE,
}


class CloudFormationParser(TextLanguageParser):
    """Parses CloudFormation and SAM templates."""

    def parse_source(self, source_code: bytes, file_path: Path) -> TextParseOutput:
        try:
            root = compose_document(source_code)
        except (yaml.YAMLError, DocumentRejected, RecursionError, UnicodeDecodeError) as error:
            logger.warning("rejected a template: %s", file_path)
            return TextParseOutput([], [], [f"Invalid template: {error}"])

        components: List[Component] = []
        references: List[SourceReference] = []
        for section, component_type in _SECTIONS.items():
            for key, body in entries(value_of(root, section)):
                logical_id = key.value
                components.append(
                    self._component(key, body, section, component_type, file_path)
                )
                if component_type == ComponentType.FUNCTION:
                    references.extend(self._references(logical_id, body))
        logger.debug("template %s: %d components", file_path, len(components))
        return TextParseOutput(components, references, [])

    def _component(
        self,
        key: Any,
        body: Any,
        section: str,
        component_type: ComponentType,
        file_path: Path,
    ) -> Component:
        type_node = value_of(body, "Type")
        declared_type = type_node.value if isinstance(type_node, yaml.ScalarNode) else section[:-1]
        line = key.start_mark.line + 1
        end_line = max([line, *(last_line(node) for node in walk_nodes(body))])
        return Component(
            id=self.make_id(file_path, key.value),
            type=component_type,
            file_path=file_path,
            line_number=line,
            end_line_number=end_line,
            language="cloudformation",
            attributes=ComponentAttributes(
                signature=f"{key.value}: {declared_type}",
                decorators=[declared_type],
                line_count=end_line - line + 1,
            ),
        )

    def _references(self, source_id: str, body: Any) -> Iterator[SourceReference]:
        depends_on = value_of(body, "DependsOn")
        if depends_on is not None:
            targets = depends_on.value if isinstance(depends_on, yaml.SequenceNode) else [depends_on]
            for target in targets:
                if isinstance(target, yaml.ScalarNode):
                    yield self._reference(source_id, target.value, target, "depends_on")
        for node in walk_nodes(body):
            yield from self._intrinsic_references(source_id, node)

    def _intrinsic_references(self, source_id: str, node: Any) -> Iterator[SourceReference]:
        """What one node references, whether written in the long or the short form."""
        intrinsics = [(node.tag[1:], node)] if node.tag.startswith("!") else []
        intrinsics += [
            (key.value.removeprefix("Fn::"), value)
            for key, value in entries(node)
            if key.value == "Ref" or key.value.startswith("Fn::")
        ]
        for name, argument in intrinsics:
            first = argument.value[0] if isinstance(argument, yaml.SequenceNode) else argument
            if not isinstance(first, yaml.ScalarNode):
                continue
            if name == "Ref":
                if not first.value.startswith(_PSEUDO_PREFIX):
                    yield self._reference(source_id, first.value, first, "ref")
            elif name == "GetAtt":
                yield self._reference(source_id, first.value.split(".")[0], first, "getatt")
            elif name == "Sub":
                yield from self._sub_references(source_id, argument, first)

    def _sub_references(
        self, source_id: str, argument: Any, template: Any
    ) -> Iterator[SourceReference]:
        local_names = set()
        if isinstance(argument, yaml.SequenceNode) and len(argument.value) > 1:
            local_names = {key.value for key, _ in entries(argument.value[1])}
        for variable in _SUB_VARIABLE.findall(template.value):
            target = variable.strip().split(".")[0]
            if not variable.strip().startswith(_PSEUDO_PREFIX) and target not in local_names:
                yield self._reference(source_id, target, template, "sub")

    def _reference(self, source_id: str, target: str, node: Any, kind: str) -> SourceReference:
        return SourceReference(source_id, target, node.start_mark.line + 1, kind)
