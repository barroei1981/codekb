"""Which language's flow rules apply to a component, and which languages a call can reach."""

from collections import defaultdict
from typing import Iterable

from ..core.models import Component

FLOW_LANGUAGE_ALIASES = {"vue": "typescript"}

# Languages whose code calls each other directly by name. Every other language is on its own.
_LANGUAGE_FAMILIES = (
    ("javascript", "typescript", "vue"),
    ("java", "kotlin", "scala", "groovy"),
    ("c", "cpp", "objective-c", "swift"),
)
_FAMILY_BY_LANGUAGE = {language: family[0] for family in _LANGUAGE_FAMILIES for language in family}


def flow_language(language: str) -> str:
    """The language whose rules read this one; a Vue component's script is TypeScript."""
    return FLOW_LANGUAGE_ALIASES.get(language, language)


def split_by_language_family(components: Iterable[Component]) -> list[list[Component]]:
    """The components grouped so that a name is only ever looked up among reachable languages."""
    families: defaultdict[str, list[Component]] = defaultdict(list)
    for component in components:
        family = _FAMILY_BY_LANGUAGE.get(component.language, component.language)
        families[family].append(component)
    return list(families.values())
