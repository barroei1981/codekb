"""Which language's flow rules apply to a component."""

FLOW_LANGUAGE_ALIASES = {"vue": "typescript"}


def flow_language(language: str) -> str:
    """The language whose rules read this one; a Vue component's script is TypeScript."""
    return FLOW_LANGUAGE_ALIASES.get(language, language)
