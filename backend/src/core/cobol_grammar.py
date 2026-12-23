"""The COBOL grammar of tree-sitter-language-pack, read from disk and never downloaded."""

from __future__ import annotations

import os

from .logging_utils import get_logger

logger = get_logger(__name__)


class GrammarUnavailable(ImportError):
    """The COBOL grammar library is not on this machine."""


def language() -> object:
    """The COBOL ``tree_sitter.Language``.

    Raises:
        GrammarUnavailable: the library was not fetched beforehand.
    """
    try:
        from tree_sitter_language_pack import CacheMissError, Pack

        # ``get_language`` would download on a miss; this never does.
        return Pack.default().language_cache_only("cobol")
    except ImportError as error:
        raise _unavailable(error) from error
    except CacheMissError as error:
        raise _unavailable(error) from error


def _unavailable(error: Exception) -> GrammarUnavailable:
    libs_dir = os.environ.get("TREE_SITTER_LANGUAGE_PACK_LIBS_DIR") or "unset"
    message = (
        f"the COBOL grammar is not available (TREE_SITTER_LANGUAGE_PACK_LIBS_DIR: {libs_dir}): "
        f"{error}"
    )
    logger.warning(f"COBOL files will be reported as skipped: {message}")
    return GrammarUnavailable(message)
