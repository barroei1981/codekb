"""Path patterns that give a language to members whose name does not say it (FR-44)."""

import json
from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple

from .config import get_config
from .logging_utils import ConfigurationError, get_logger
from .path_patterns import MAX_LINE_LENGTH, IgnorePatternSet, line_rejection

logger = get_logger(__name__)

CONFIG_KEY = "analysis.language_path_patterns"
STATUS_FIELD = "language_path_patterns"
MAX_PATTERNS = 200


class LanguagePathPattern(NamedTuple):
    """One compiled pattern; ``matcher`` applies the exclude-pattern glob rules to it."""

    pattern: str
    language: str
    matcher: IgnorePatternSet

    def matches(self, rel_posix: str) -> bool:
        return self.matcher.decide(rel_posix, is_dir=False)


class LanguagePatternError(ValueError):
    """A refused entry: its position in the list, counted from 0, and why."""

    def __init__(self, index: int, reason: str) -> None:
        super().__init__(f"language path pattern {index}: {reason}")
        self.index = index
        self.reason = reason


def known_languages() -> set[str]:
    return {
        *get_config("analysis.supported_languages", {}),
        *get_config("analysis.unsupported_languages", {}),
    }


def _rejection_reason(entry: Any, known: Collection[str]) -> str | None:
    pattern = entry.get("pattern") if isinstance(entry, Mapping) else None
    if not isinstance(pattern, str) or not pattern.strip():
        return "empty"
    pattern = pattern.strip()
    if len(pattern) > MAX_LINE_LENGTH:
        return "too_long"
    if pattern.startswith("!"):
        return "negation_not_allowed"
    if line_rejection(pattern, "deployment") is not None:
        return "invalid_glob"
    language = entry.get("language")
    if not isinstance(language, str) or language not in known:
        return "unknown_language"
    return None


def _compiled(entry: Mapping[str, str]) -> LanguagePathPattern:
    pattern = entry["pattern"].strip()
    return LanguagePathPattern(pattern, entry["language"], IgnorePatternSet(deployment=[pattern]))


def validate_language_patterns(
    entries: Sequence[Mapping[str, str]], known_languages: Collection[str]
) -> list[LanguagePatternError]:
    if len(entries) > MAX_PATTERNS:
        return [LanguagePatternError(MAX_PATTERNS, "too_many")]
    return [
        LanguagePatternError(index, reason)
        for index, entry in enumerate(entries)
        if (reason := _rejection_reason(entry, known_languages)) is not None
    ]


def compile_language_patterns(
    entries: Sequence[Mapping[str, str]], known_languages: Collection[str]
) -> list[LanguagePathPattern]:
    """Compile the entries in order, raising the first ``LanguagePatternError``."""
    errors = validate_language_patterns(entries, known_languages)
    if errors:
        raise errors[0]
    return [_compiled(entry) for entry in entries]


def configured_language_patterns() -> list[Any]:
    """The deployment list; the environment variable delivers it as a JSON string."""
    value = get_config(CONFIG_KEY, [])
    if isinstance(value, str):
        try:
            value = json.loads(value or "[]")
        except json.JSONDecodeError as e:
            raise ConfigurationError(f"{CONFIG_KEY} is not valid JSON: {e.msg}") from e
    if not isinstance(value, list):
        raise ConfigurationError(f"{CONFIG_KEY} must be a list of pattern and language entries")
    return value


def validate_deployment_language_patterns() -> None:
    """Refuse to start on an invalid deployment list."""
    entries = configured_language_patterns()
    errors = validate_language_patterns(entries, known_languages())
    for error in errors:
        logger.error(str(error))
    if errors:
        raise ConfigurationError(f"{CONFIG_KEY} has {len(errors)} invalid entries")
    logger.info(f"language path patterns loaded: {len(entries)}")


def _usable_patterns(entries: Sequence[Any]) -> list[LanguagePathPattern]:
    """A recorded list outlives the configuration it was checked against: skip what no longer fits."""
    known = known_languages()
    usable = [entry for entry in entries if _rejection_reason(entry, known) is None]
    if len(usable) != len(entries):
        logger.warning(f"language path patterns skipped: {len(entries) - len(usable)}")
    return [_compiled(entry) for entry in usable]


def language_patterns_for_space(status: Mapping[str, Any]) -> list[LanguagePathPattern]:
    """The patterns recorded in the space status, or the configured list for a first analysis."""
    recorded = status.get(STATUS_FIELD)
    return _usable_patterns(configured_language_patterns() if recorded is None else recorded)


def language_patterns_for_refresh(prior_status: Mapping[str, Any]) -> list[LanguagePathPattern]:
    """Like ``language_patterns_for_space``; a space with no recorded list has no patterns."""
    return language_patterns_for_space({STATUS_FIELD: [], **prior_status})


def recorded_pattern_fields() -> dict[str, list[Any]]:
    """The status.json field a new space records; left out while nothing is configured."""
    entries = configured_language_patterns()
    return {STATUS_FIELD: entries} if entries else {}
