"""The COBOL grammar for the tests that parse COBOL: a missing one fails them."""

import pytest

from src.core import cobol_grammar

FETCH_INSTRUCTION = (
    "COBOL grammar not prefetched. In backend/ run "
    "`uv run python -m src.core.grammar_fetch --dest ~/.cache/codekb-grammars --languages cobol`, "
    "then set TREE_SITTER_LANGUAGE_PACK_LIBS_DIR to that directory."
)


def missing_cobol_hint() -> str:
    """The fetch instruction when the grammar is missing, else nothing."""
    try:
        cobol_grammar.language()
    except cobol_grammar.GrammarUnavailable:
        return f"\n{FETCH_INSTRUCTION}"
    return ""


def require_cobol_grammar() -> None:
    try:
        cobol_grammar.language()
    except cobol_grammar.GrammarUnavailable:
        pytest.fail(FETCH_INSTRUCTION, pytrace=False)
