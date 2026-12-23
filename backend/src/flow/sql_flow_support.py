"""Resolving the objects SQL definitions reference."""

from typing import Dict, Mapping, Optional

from ..core.models import Component

_KEY_PREFIX = "sql:"
_BARE_KEY_PREFIX = "sql-bare:"


def _object_name(component: Component) -> str:
    """The schema-qualified name a SQL component's id ends in."""
    local_id = component.id.split("::")[-1]
    prefix_end = ">." if ">." in local_id else "."
    return local_id.split(prefix_end, 1)[-1].split("#")[0]


def add_sql_object_name(lookup: Dict[str, str], component: Component) -> None:
    """Index a SQL object by ``schema.name``, and by bare name while only one object has it."""
    if component.language != "sql":
        return
    name = _object_name(component)
    lookup.setdefault(f"{_KEY_PREFIX}{name}", component.id)
    bare_key = f"{_BARE_KEY_PREFIX}{name.split('.')[-1]}"
    # An empty entry marks a name that two objects share.
    lookup[bare_key] = component.id if lookup.get(bare_key, component.id) == component.id else ""


def resolve_object(name: str, lookup: Mapping[str, str]) -> Optional[str]:
    """The SQL object ``name`` refers to.

    The exact name comes first. Without a match, an unqualified reference takes the one
    object of that bare name, and a qualified one only an object defined without a schema.
    """
    exact = lookup.get(f"{_KEY_PREFIX}{name}")
    if exact:
        return exact
    if "." in name:
        return lookup.get(f"{_KEY_PREFIX}{name.split('.')[-1]}")
    return lookup.get(f"{_BARE_KEY_PREFIX}{name}") or None
