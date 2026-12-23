"""Reads a repository's ``.codekbignore`` and builds the effective ignore set of a space."""

from pathlib import Path
from typing import Any, Dict, List, Tuple

from .config import get_config
from .file_utils import LEGACY_DEFAULT_EXCLUDE_PATTERNS
from .logging_utils import get_logger
from .path_patterns import IgnorePatternSet, PatternError, parse_ignore_lines

logger = get_logger(__name__)

CODEKBIGNORE_FILENAME = ".codekbignore"
MAX_FILE_BYTES = 64 * 1024
MAX_FILE_LINES = 1000


def _file_level_error(reason: str) -> Tuple[List[str], List[PatternError]]:
    return [], [PatternError(line=0, reason=reason)]


def read_codekbignore(source_root: Path) -> Tuple[List[str], List[PatternError]]:
    """Return the valid pattern lines of ``<source_root>/.codekbignore`` and the rejected ones.

    A missing file is not an error. A symbolic link, an unreadable file and an
    oversized file are reported with line 0; an oversized file is truncated.
    """
    ignore_path = source_root / CODEKBIGNORE_FILENAME
    if ignore_path.is_symlink():
        return _file_level_error("symlink")
    if not ignore_path.is_file():
        return [], []

    try:
        with ignore_path.open("rb") as ignore_file:
            content = ignore_file.read(MAX_FILE_BYTES + 1)
        truncated = len(content) > MAX_FILE_BYTES
        if truncated:
            content = content[: content.rfind(b"\n") + 1]
        text = content.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return _file_level_error("unreadable")

    all_lines = text.splitlines()
    if len(all_lines) > MAX_FILE_LINES:
        truncated = True
    valid_lines, errors = parse_ignore_lines(
        "\n".join(all_lines[:MAX_FILE_LINES]), origin="repository"
    )
    if truncated:
        errors.append(PatternError(line=0, reason="truncated"))
    return valid_lines, errors


def ignore_set_for_space(status: Dict[str, Any], source_root: Path) -> IgnorePatternSet:
    """The deployment, repository and space patterns that apply to a space's source.

    Deployment patterns are the ones recorded in the space status, or the
    configured list when none is recorded yet (the first analysis).
    """
    repository_lines, _ = read_codekbignore(source_root)
    return IgnorePatternSet(
        deployment=status.get("exclude_patterns", get_config("analysis.exclude_patterns", [])),
        repository=repository_lines,
        space=status.get("space_ignore_patterns", []),
    )


def ignore_set_for_refresh(prior_status: Dict[str, Any], clone_dir: Path) -> IgnorePatternSet:
    """Like ``ignore_set_for_space``; a space with no recorded patterns uses the legacy list."""
    return ignore_set_for_space(
        {"exclude_patterns": LEGACY_DEFAULT_EXCLUDE_PATTERNS, **prior_status}, clone_dir
    )


def ignore_status_fields(
    source_root: Path, space_id: str, prior_status: Dict[str, Any] | None = None
) -> Dict[str, Any]:
    """The status.json fields that record what ``.codekbignore`` contributed to a run.

    A field is left out while it is empty and was never recorded, so a space
    without a ``.codekbignore`` keeps the status it always had; a field that
    was recorded before is kept, so that it is cleared when the file is gone.
    """
    valid_lines, errors = read_codekbignore(source_root)
    negation_count = sum(1 for line in valid_lines if line.startswith("!"))
    logger.info(
        "codekbignore loaded: space=%s lines=%d negations=%d",
        space_id,
        len(valid_lines),
        negation_count,
    )
    if errors:
        logger.warning(
            "codekbignore lines rejected: space=%s count=%d lines=%s",
            space_id,
            len(errors),
            [error.line for error in errors],
        )
    fields: Dict[str, Any] = {
        "repository_ignore_patterns": valid_lines,
        "ignore_file_errors": [{"line": error.line, "reason": error.reason} for error in errors],
    }
    recorded = prior_status or {}
    return {name: value for name, value in fields.items() if value or name in recorded}
