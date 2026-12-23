"""Resolving what a COBOL PERFORM names."""

from typing import Dict, Mapping, Optional

from ..core.models import Component
from .namespace_provider import NamespaceProvider



def _member_name(component: Component) -> tuple[str, ...]:
    return (component.file_path.stem.upper(),)


COPYBOOK_PROVIDER = NamespaceProvider("copybook", "copybook", _member_name, scoped=False)

_PROGRAM_KEY_PREFIX = "cobol-program:"
_COMPONENT_KEY_PREFIX = "cobol:"


def add_cobol_paragraph(lookup: Dict[str, str], component: Component) -> None:
    """Index a COBOL component and the program it belongs to."""
    if component.language != "cobol":
        return
    is_program = "program" in component.attributes.decorators
    # A section or paragraph id is its program's id and its own name, which has no dot.
    program_id = component.id if is_program else component.id.rsplit(".", 1)[0]
    lookup[f"{_PROGRAM_KEY_PREFIX}{component.id}"] = program_id
    lookup[f"{_COMPONENT_KEY_PREFIX}{component.id}"] = component.id


def resolve_paragraph(name: str, program_id: str, lookup: Mapping[str, str]) -> Optional[str]:
    """The paragraph or section ``name`` of the program; PERFORM never leaves its program."""
    return lookup.get(f"{_COMPONENT_KEY_PREFIX}{program_id}.{name}")


def resolve_perform(name: str, component_id: str, lookup: Mapping[str, str]) -> Optional[str]:
    """The target of a PERFORM written in ``component_id``."""
    program_id = lookup.get(f"{_PROGRAM_KEY_PREFIX}{component_id}")
    return resolve_paragraph(name, program_id, lookup) if program_id else None
