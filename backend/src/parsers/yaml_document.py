"""Reading a YAML or JSON document as a node graph: nothing is constructed, so no tag runs code."""

from __future__ import annotations

import json
from typing import Any, Iterator

import yaml

MAX_NODES = 200_000
_CORE_TAG_PREFIX = "tag:yaml.org,2002:"
_CORE_TAGS = frozenset(
    _CORE_TAG_PREFIX + name
    for name in ("map", "seq", "str", "int", "bool", "float", "null", "timestamp", "merge", "value")
)


class DocumentRejected(ValueError):
    """The document holds something it may not."""


def compose_document(source_code: bytes) -> Any:
    """The node graph of the document, its marks being positions in the file.

    Raises:
        yaml.YAMLError, DocumentRejected, RecursionError, UnicodeDecodeError: On a document
            that cannot be read, is too large or carries a tag of its own language.
    """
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
    for count, node in enumerate(walk_nodes(root), start=1):
        if count > MAX_NODES:
            raise DocumentRejected(f"more than {MAX_NODES} nodes")
        if not (node.tag in _CORE_TAGS or node.tag.startswith("!")):
            raise DocumentRejected(f"unsupported tag {node.tag!r}")
    return root


def walk_nodes(root: Any) -> Iterator[Any]:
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


def entries(mapping: Any) -> Iterator[tuple[Any, Any]]:
    """The key and value nodes of a mapping whose keys are scalars."""
    if isinstance(mapping, yaml.MappingNode):
        for key, value in mapping.value:
            if isinstance(key, yaml.ScalarNode):
                yield key, value


def value_of(mapping: Any, name: str) -> Any:
    return next((value for key, value in entries(mapping) if key.value == name), None)


def last_line(node: Any) -> int:
    """The last line ``node`` puts text on; 0 for a block collection, whose end is loose."""
    if not isinstance(node, yaml.ScalarNode) and not node.flow_style:
        return 0
    # A block scalar ends at column 0 of the line after its text.
    return node.end_mark.line + (1 if node.end_mark.column else 0)
