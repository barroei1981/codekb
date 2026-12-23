"""Space settings kept as top-level fields of status.json: patterns and the model choice."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

from ..core.file_utils import LEGACY_DEFAULT_EXCLUDE_PATTERNS
from ..core.language_patterns import (
    SPACE_STATUS_FIELD,
    LanguagePatternError,
    known_languages,
    validate_language_patterns,
)
from ..core.language_patterns import STATUS_FIELD as DEPLOYMENT_PATTERNS_FIELD
from ..core.llm_settings import ModelNotAllowed, Workload, allowed_models, resolve
from ..core.path_patterns import PatternError, parse_ignore_lines
from .errors import ServiceError, SpaceNotFoundError

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = logging.getLogger(__name__)

MAX_SPACE_PATTERNS = 200
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


class InvalidIgnorePatterns(ServiceError):
    """Raised when lines of a space's ignore patterns are rejected; nothing was saved."""

    def __init__(self, errors: list[PatternError]) -> None:
        super().__init__("Invalid ignore patterns", status_code=422)
        self.errors = errors


def validate_space_ignore_patterns(lines: list[str]) -> list[str]:
    """The effective lines of a submitted list (blank lines and comments dropped).

    Raises InvalidIgnorePatterns naming each rejected entry by its 1-based position.
    """
    effective: list[str] = []
    errors: list[PatternError] = []
    for position, line in enumerate(lines, start=1):
        if _CONTROL_CHARACTERS.search(line):
            errors.append(PatternError(position, "control characters are not allowed"))
            continue
        valid_lines, line_errors = parse_ignore_lines(line, origin="space")
        effective.extend(valid_lines)
        errors.extend(PatternError(position, error.reason) for error in line_errors)
    if errors:
        raise InvalidIgnorePatterns(errors)
    return effective


def validate_model_choice(model_id: str | None) -> None:
    """Raises ModelNotAllowed unless ``model_id`` is None (the deployment default) or allowed."""
    if model_id is not None and model_id not in allowed_models():
        raise ModelNotAllowed(model_id)


class InvalidLanguagePatterns(ServiceError):
    """Raised when entries of a space's language patterns are rejected; nothing was saved."""

    def __init__(self, errors: list[LanguagePatternError]) -> None:
        super().__init__(
            "Some language patterns are invalid; nothing was saved.", status_code=422
        )
        self.errors = errors


def validate_space_language_patterns(entries: list[dict[str, str]]) -> list[dict[str, str]]:
    """The entries as stored. Raises InvalidLanguagePatterns naming each rejected one."""
    errors = validate_language_patterns(entries, known_languages())
    if errors:
        raise InvalidLanguagePatterns(errors)
    return [{**entry, "pattern": entry["pattern"].strip()} for entry in entries]


class SpaceSettings:
    """Reads and changes the settings a space keeps in its status."""

    def __init__(self, facade: "CodeKBService") -> None:
        self._facade = facade

    def ignore_patterns_view(self, space_id: str, *, editable: bool) -> dict[str, Any]:
        """The patterns that apply to a space by source. Raises SpaceNotFoundError."""
        status = self._facade._read_status(space_id)
        if status is None:
            raise SpaceNotFoundError(space_id)
        return {
            "deployment": list(status.get("exclude_patterns", LEGACY_DEFAULT_EXCLUDE_PATTERNS)),
            "repository": list(status.get("repository_ignore_patterns", [])),
            "space": list(status.get("space_ignore_patterns", [])),
            "editable": editable,
            "applies_from": "next_refresh",
        }

    def save_space_ignore_patterns(self, space_id: str, patterns: list[str]) -> None:
        """Store already validated lines. Raises SpaceNotFoundError or SpaceBusyError."""
        if self._facade._read_status(space_id) is None:
            raise SpaceNotFoundError(space_id)
        with self._facade.space_lock.hold(space_id, "settings"):
            self._facade.status_store.change_status(
                space_id, lambda current: {**current, "space_ignore_patterns": patterns}
            )
        logger.info("space ignore patterns saved: space=%s count=%d", space_id, len(patterns))

    def language_patterns_view(self, space_id: str, *, editable: bool) -> dict[str, Any]:
        """The language path patterns of a space by source. Raises SpaceNotFoundError."""
        status = self._facade._read_status(space_id)
        if status is None:
            raise SpaceNotFoundError(space_id)
        return {
            "deployment": list(status.get(DEPLOYMENT_PATTERNS_FIELD, [])),
            "space": list(status.get(SPACE_STATUS_FIELD, [])),
            "languages": sorted(known_languages()),
            "editable": editable,
        }

    def save_space_language_patterns(self, space_id: str, entries: list[dict[str, str]]) -> None:
        """Store already validated entries. Raises SpaceNotFoundError or SpaceBusyError."""
        if self._facade._read_status(space_id) is None:
            raise SpaceNotFoundError(space_id)
        with self._facade.space_lock.hold(space_id, "settings"):
            self._facade.status_store.change_status(
                space_id, lambda current: {**current, SPACE_STATUS_FIELD: entries}
            )
        logger.info("language patterns saved: space=%s count=%d", space_id, len(entries))

    def model_setting(self, space_id: str) -> dict[str, str | None]:
        """The model a space chose (None for the deployment default) and the one its runs use.

        Raises SpaceNotFoundError.
        """
        status = self._facade._read_status(space_id)
        if status is None:
            raise SpaceNotFoundError(space_id)
        model_id = status.get("model_id")
        return {
            "model_id": model_id,
            "effective_model_id": model_id or resolve(Workload.SUMMARIZATION).model_id,
        }

    def set_model(self, space_id: str, model_id: str | None) -> dict[str, str | None]:
        """Store the model of a space, or clear the choice with None; ``model_id`` is already
        checked by :func:`validate_model_choice`. Raises SpaceNotFoundError or SpaceBusyError.
        """
        self.model_setting(space_id)
        with self._facade.space_lock.hold(space_id, "settings"):
            self._facade.status_store.change_status(
                space_id,
                lambda current: {
                    **{name: value for name, value in current.items() if name != "model_id"},
                    **({} if model_id is None else {"model_id": model_id}),
                },
            )
        logger.info("Space model set: space_id=%s model_id=%s", space_id, model_id)
        return self.model_setting(space_id)
