"""The tree-sitter grammar of every language, as one table."""

from __future__ import annotations

from importlib import import_module
from typing import Iterable, NamedTuple

from tree_sitter import Language

from .logging_utils import get_logger

logger = get_logger(__name__)


class GrammarSpec(NamedTuple):
    """Where the grammar of one language comes from; a ``required`` one must load."""

    language: str
    module: str
    function: str = "language"
    required: bool = False


GRAMMARS: dict[str, GrammarSpec] = {
    spec.language: spec
    for spec in (
        GrammarSpec("python", "tree_sitter_python", required=True),
        GrammarSpec("typescript", "tree_sitter_typescript", "language_typescript"),
        GrammarSpec("javascript", "tree_sitter_javascript"),
        GrammarSpec("java", "tree_sitter_java"),
        GrammarSpec("kotlin", "tree_sitter_kotlin"),
        GrammarSpec("go", "tree_sitter_go"),
        GrammarSpec("csharp", "tree_sitter_c_sharp"),
        GrammarSpec("rust", "tree_sitter_rust"),
        GrammarSpec("cpp", "tree_sitter_cpp"),
        # C has its own grammar; it shares the C/C++ parser class.
        GrammarSpec("c", "tree_sitter_c"),
        GrammarSpec("php", "tree_sitter_php", "language_php"),
        GrammarSpec("ruby", "tree_sitter_ruby"),
        GrammarSpec("terraform", "tree_sitter_hcl"),
        # The PyPI grammar lags the language: it cannot parse Dart 3.13 declaring
        # constructors, which the name-trust check refuses. See docs/languages.md.
        GrammarSpec("dart", "tree_sitter_dart"),
        GrammarSpec("scala", "tree_sitter_scala"),
        GrammarSpec("groovy", "tree_sitter_groovy"),
        GrammarSpec("sql", "tree_sitter_sql"),
        GrammarSpec("objective-c", "tree_sitter_objc"),
        GrammarSpec("swift", "tree_sitter_swift"),
        # A .vue file is read by the TypeScript grammar with everything but script blanked.
        GrammarSpec("vue", "tree_sitter_typescript", "language_typescript"),
        GrammarSpec("cobol", "src.core.cobol_grammar"),
    )
}


def load_grammars(supported: Iterable[str]) -> dict[str, Language]:
    """The grammars of the ``supported`` languages that load, keyed by language.

    A grammar that cannot be imported or built is logged and left out, so its files are
    reported as skipped.

    Raises:
        ImportError: a required grammar did not load.
    """
    wanted = set(supported)
    loaded: dict[str, Language] = {}
    for spec in GRAMMARS.values():
        if spec.language not in wanted:
            continue
        try:
            grammar = getattr(import_module(spec.module), spec.function)
            built = grammar()
            # tree-sitter-language-pack hands out a Language, the grammar packages a pointer to one.
            loaded[spec.language] = built if isinstance(built, Language) else Language(built)
        except Exception as error:
            logger.error(f"Failed to load the {spec.language} grammar: {error}")
            if spec.required:
                raise ImportError(f"Could not load the {spec.language} grammar: {error}")
    return loaded


def grammar_version(language: str) -> str:
    """The version the grammar package of ``language`` declares, or ``unknown``."""
    try:
        return getattr(import_module(GRAMMARS[language].module), "__version__", "unknown")
    except ImportError:
        return "unknown"
