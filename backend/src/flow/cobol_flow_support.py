"""Resolving what a COBOL PERFORM names."""

from typing import Dict, Mapping, Optional

from ..core.models import Component, ComponentType
from .namespace_provider import NamespaceProvider



def _member_name(component: Component) -> tuple[str, ...]:
    return (component.file_path.stem.upper(),)


def _program_names(program: Component) -> tuple[str, ...]:
    """The PROGRAM-ID, and for a program that is not nested the member that holds it."""
    names = (program.get_simple_name().upper(),)
    return names if program.parent_component else (*names, *_member_name(program))


PROGRAM_PROVIDER = NamespaceProvider("program", "program", _program_names, scoped=False)
COPYBOOK_PROVIDER = NamespaceProvider("copybook", "copybook", _member_name, scoped=False)

_PROGRAM_KEY_PREFIX = "cobol-program:"
_COMPONENT_KEY_PREFIX = "cobol:"
# Holds the program a CALL name means, or "" when several programs answer to it.
_CALL_KEY_PREFIX = "cobol-call:"


def add_cobol_paragraph(lookup: Dict[str, str], component: Component) -> None:
    """Index a COBOL component and the program it belongs to, and a program by its names."""
    decorators = component.attributes.decorators
    # A copybook and its records hold no statements of their own program.
    if component.language != "cobol" or "copybook" in decorators or component.type is not ComponentType.FUNCTION:
        return
    is_program = "program" in decorators
    if is_program:
        for name in PROGRAM_PROVIDER.keys(component):
            key = f"{_CALL_KEY_PREFIX}{name}"
            lookup[key] = component.id if lookup.get(key, component.id) == component.id else ""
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


def resolve_called_program(
    name: str, component_id: str, lookup: Mapping[str, str]
) -> Optional[str]:
    """The program a CALL in ``component_id`` means, when exactly one answers to ``name``."""
    if f"{_PROGRAM_KEY_PREFIX}{component_id}" not in lookup:
        return None
    return lookup.get(f"{_CALL_KEY_PREFIX}{name}") or None
