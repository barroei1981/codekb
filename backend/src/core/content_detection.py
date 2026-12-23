"""Recognising a language by what a file holds, where its extension is shared."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

HEAD_BYTES = 256 * 1024

_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_VERSION_KEY = "AWSTemplateFormatVersion"
_RESOURCE_PREFIX = "AWS::"
_OPENING = (yaml.MappingStartEvent, yaml.SequenceStartEvent)
_CLOSING = (yaml.MappingEndEvent, yaml.SequenceEndEvent)


def holds_language(language: str, path: Path) -> bool:
    """Whether the start of the file shows it is written in ``language``."""
    detector = _DETECTORS.get(language)
    if detector is None:
        return False
    try:
        with path.open("rb") as source:
            head = source.read(HEAD_BYTES)
    except OSError:
        return False
    return detector(path, head)


def looks_like_cloudformation(path: Path, head: bytes) -> bool:
    """True for a CloudFormation or SAM template.

    It has a top-level ``AWSTemplateFormatVersion`` key, or a top-level ``Resources``
    mapping with an entry whose ``Type`` starts with ``AWS::``. Only parser events are
    read, so no tag is ever constructed.
    """
    if _VERSION_KEY.encode() not in head and _RESOURCE_PREFIX.encode() not in head:
        return False
    text = head.decode("utf-8", errors="replace")
    if path.suffix.lower() == ".json":
        try:
            return _is_template(json.loads(text))
        except (ValueError, RecursionError):
            pass  # A truncated head, or JSON with comments: read it as YAML events.
    return _events_show_template(text)


def _is_template(document: object) -> bool:
    if not isinstance(document, dict):
        return False
    if _VERSION_KEY in document:
        return True
    resources = document.get("Resources")
    return isinstance(resources, dict) and any(
        isinstance(resource, dict) and str(resource.get("Type", "")).startswith(_RESOURCE_PREFIX)
        for resource in resources.values()
    )


def _events_show_template(text: str) -> bool:
    # One frame per open collection: [the key it sits under, the pending key, is a mapping].
    frames: list[list] = []
    try:
        for event in yaml.parse(text, Loader=_YAML_LOADER):
            if isinstance(event, _CLOSING):
                frames.pop()
                continue
            if not isinstance(event, (*_OPENING, yaml.ScalarEvent, yaml.AliasEvent)):
                continue
            parent = frames[-1] if frames else None
            key = None
            if parent is not None and parent[2]:
                if parent[1] is None:
                    # This node is a key; a collection used as a key is opened below.
                    parent[1] = getattr(event, "value", "")
                    if len(frames) == 1 and parent[1] == _VERSION_KEY:
                        return True
                    if not isinstance(event, _OPENING):
                        continue
                else:
                    key, parent[1] = parent[1], None
            if isinstance(event, _OPENING):
                frames.append([key, None, isinstance(event, yaml.MappingStartEvent)])
            elif (
                key == "Type"
                and len(frames) == 3
                and frames[1][0] == "Resources"
                and str(getattr(event, "value", "")).startswith(_RESOURCE_PREFIX)
            ):
                return True
    except (yaml.YAMLError, RecursionError):
        return False  # Nothing recognisable before the point the text stops being YAML.
    return False


_DETECTORS = {"cloudformation": looks_like_cloudformation}
