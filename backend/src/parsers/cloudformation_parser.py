"""CloudFormation and SAM templates, in YAML or JSON, read without any AWS service.

Resources and outputs are FUNCTION components, as Terraform blocks are, so the flow analyzer
scans what they reference; parameters are VARIABLE components. The template is composed into a
node graph and walked: nothing is constructed from it, so no tag can run code, and an alias is
visited once rather than expanded.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Iterator, List

import yaml

from ..core.models import Component, ComponentAttributes, ComponentType
from .base_parser import SourceReference, TextLanguageParser, TextParseOutput

logger = logging.getLogger(__name__)

MAX_NODES = 200_000
_PSEUDO_PREFIX = "AWS::"
_CORE_TAG_PREFIX = "tag:yaml.org,2002:"
_CORE_TAGS = frozenset(
    _CORE_TAG_PREFIX + name
    for name in ("map", "seq", "str", "int", "bool", "float", "null", "timestamp", "merge", "value")
)
_SUB_VARIABLE = re.compile(r"\$\{([^!}][^}]*)\}")
_SECTIONS = {
    "Resources": ComponentType.FUNCTION,
    "Outputs": ComponentType.FUNCTION,
    "Parameters": ComponentType.VARIABLE,
}


class _TemplateRejected(ValueError):
    """The document holds something a template may not."""


class CloudFormationParser(TextLanguageParser):
    """Parses CloudFormation and SAM templates."""

    def parse_source(self, source_code: bytes, file_path: Path) -> TextParseOutput:
        try:
            root = self._compose(source_code)
        except (yaml.YAMLError, _TemplateRejected, RecursionError, UnicodeDecodeError) as error:
            logger.warning("rejected a template: %s", file_path)
            return TextParseOutput([], [], [f"Invalid template: {error}"])

        components: List[Component] = []
        references: List[SourceReference] = []
        for section, component_type in _SECTIONS.items():
            for key, body in self._entries(self._value(root, section)):
                logical_id = key.value
                components.append(
                    self._component(key, body, section, component_type, file_path)
                )
                if component_type == ComponentType.FUNCTION:
                    references.extend(self._references(logical_id, body))
        logger.debug("template %s: %d components", file_path, len(components))
        return TextParseOutput(components, references, [])

    def _compose(self, source_code: bytes) -> Any:
        """The node graph of the document, its marks being positions in the file."""
        text = source_code.decode("utf-8-sig")
        try:
            root = yaml.compose(text, Loader=yaml.SafeLoader)
        except yaml.YAMLError as error:
            # Tab-indented JSON is valid JSON that the YAML scanner refuses; with each tab
            # read as a space, lines and columns stay where they are.
            try:
                json.loads(text)
            except ValueError:
                raise error from None
            root = yaml.compose(text.replace("\t", " "), Loader=yaml.SafeLoader)
        self._validate(root)
        return root

    def _validate(self, root: Any) -> None:
        """Refuse a document that is too large or that carries a tag other than an intrinsic."""
        for count, node in enumerate(self._walk(root), start=1):
            if count > MAX_NODES:
                raise _TemplateRejected(f"more than {MAX_NODES} nodes")
            if not (node.tag in _CORE_TAGS or node.tag.startswith("!")):
                raise _TemplateRejected(f"unsupported tag {node.tag!r}")

    def _walk(self, root: Any) -> Iterator[Any]:
        """Every node under ``root`` once, however many aliases point at it."""
        seen: set[int] = set()
        pending = [root] if root is not None else []
        while pending:
            node = pending.pop()
            if id(node) in seen:
                continue
            seen.add(id(node))
            yield node
            if isinstance(node, yaml.MappingNode):
                for key, value in node.value:
                    pending.extend((value, key))
            elif isinstance(node, yaml.SequenceNode):
                pending.extend(node.value)

    def _entries(self, mapping: Any) -> Iterator[tuple[Any, Any]]:
        if isinstance(mapping, yaml.MappingNode):
            for key, value in mapping.value:
                if isinstance(key, yaml.ScalarNode):
                    yield key, value

    def _value(self, mapping: Any, name: str) -> Any:
        return next((value for key, value in self._entries(mapping) if key.value == name), None)

    def _component(
        self,
        key: Any,
        body: Any,
        section: str,
        component_type: ComponentType,
        file_path: Path,
    ) -> Component:
        type_node = self._value(body, "Type")
        declared_type = type_node.value if isinstance(type_node, yaml.ScalarNode) else section[:-1]
        line = key.start_mark.line + 1
        end_line = max([line, *(self._last_line(node) for node in self._walk(body))])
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

    def _last_line(self, node: Any) -> int:
        """The last line ``node`` puts text on; 0 for a block collection, whose end is loose."""
        if not isinstance(node, yaml.ScalarNode) and not node.flow_style:
            return 0
        # A block scalar ends at column 0 of the line after its text.
        return node.end_mark.line + (1 if node.end_mark.column else 0)

    def _references(self, source_id: str, body: Any) -> Iterator[SourceReference]:
        depends_on = self._value(body, "DependsOn")
        if depends_on is not None:
            targets = depends_on.value if isinstance(depends_on, yaml.SequenceNode) else [depends_on]
            for target in targets:
                if isinstance(target, yaml.ScalarNode):
                    yield self._reference(source_id, target.value, target, "depends_on")
        for node in self._walk(body):
            yield from self._intrinsic_references(source_id, node)

    def _intrinsic_references(self, source_id: str, node: Any) -> Iterator[SourceReference]:
        """What one node references, whether written in the long or the short form."""
        intrinsics = [(node.tag[1:], node)] if node.tag.startswith("!") else []
        intrinsics += [
            (key.value.removeprefix("Fn::"), value)
            for key, value in self._entries(node)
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
            local_names = {key.value for key, _ in self._entries(argument.value[1])}
        for variable in _SUB_VARIABLE.findall(template.value):
            target = variable.strip().split(".")[0]
            if not variable.strip().startswith(_PSEUDO_PREFIX) and target not in local_names:
                yield self._reference(source_id, target, template, "sub")

    def _reference(self, source_id: str, target: str, node: Any, kind: str) -> SourceReference:
        return SourceReference(source_id, target, node.start_mark.line + 1, kind)
