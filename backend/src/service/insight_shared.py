"""What the insight queries share: where components live and which names are not unique."""

from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from ..analysis.orchestrator import AnalysisContext
from ..core.models import SPACE_SEP, Component, ComponentType, derive_display_name
from ..flow.flow_language import split_by_language_family

LINK_BASIS = "inferred_from_source_names"
_CALLABLE_TYPES = (ComponentType.FUNCTION, ComponentType.METHOD)


def components_by_path(
    context: AnalysisContext, components: Iterable[Component]
) -> dict[str, list[Component]]:
    """Components by their file path relative to the space's source root."""
    root = Path(context.knowledge_base.source_directory)
    by_path: dict[str, list[Component]] = {}
    for component in components:
        path = Path(component.file_path)
        relative = path.relative_to(root) if path.is_relative_to(root) else path
        by_path.setdefault(relative.as_posix(), []).append(component)
    return by_path


def components_with_shared_names(context: AnalysisContext) -> set[str]:
    """Components whose name another one of a reachable language also has.

    A call names its target, so a link to (or missing from) any of them may belong to another.
    """
    shared: set[str] = set()
    for family in split_by_language_family(context.catalog.get_all_components()):
        keys = {
            component.id: (component.type in _CALLABLE_TYPES, component.get_simple_name())
            for component in family
        }
        counts = Counter(keys.values())
        shared.update(component_id for component_id, key in keys.items() if counts[key] > 1)
    return shared


def find_components(space_id: str, context: AnalysisContext, name: str) -> list[str]:
    """Ids of the components ``name`` means: an id, else a display name, else a file path."""
    components = context.catalog.get_all_components()
    local_name = name.removeprefix(f"{space_id}{SPACE_SEP}")
    ids = {component.id for component in components}
    for candidate in (name, f"{space_id}{SPACE_SEP}{name}"):
        if candidate in ids:
            return [candidate]
    by_label = [c.id for c in components if display_name(c) == local_name]
    if by_label:
        return by_label
    return [c.id for c in components_by_path(context, components).get(local_name, ())]


def display_name(component: Component) -> str:
    return derive_display_name(
        component.id,
        component.language,
        parent_component=component.parent_component,
        accessor_kind=component.attributes.accessor_kind,
    )
