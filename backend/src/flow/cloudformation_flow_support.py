"""Resolving the references a CloudFormation template makes to itself."""

from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from ..core.models import Component
from ..parsers.base_parser import TextLanguageParser


def _key(file_path: Path, name: str) -> str:
    return f"template:{file_path}:{name}"


def add_template_name(
    lookup: Dict[str, str], component: Component, language_parsers: Mapping[str, Any]
) -> None:
    """Index a component of a tree-less file by file and name."""
    if isinstance(language_parsers.get(component.language), TextLanguageParser):
        lookup[_key(component.file_path, component.get_simple_name())] = component.id


def resolve_reference(target: str, file_path: Path, lookup: Mapping[str, str]) -> Optional[str]:
    """A logical id means something only inside its own template."""
    return lookup.get(_key(file_path, target))
