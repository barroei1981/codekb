"""The grammar table: every language loads, a missing one is left out, Python is required."""

import logging
import sys

import pytest

from src.core.grammar_loading import GRAMMARS, grammar_version, load_grammars
from src.parsers import ParserFactory


def test_all_existing_languages_load():
    assert set(GRAMMARS) == set(ParserFactory.get_supported_languages())
    assert set(load_grammars(GRAMMARS)) == set(GRAMMARS)


def test_only_the_supported_languages_are_loaded():
    assert list(load_grammars(["python", "go"])) == ["python", "go"]


def test_missing_optional_grammar_is_skipped(monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "tree_sitter_go", None)
    with caplog.at_level(logging.ERROR, logger="src.core.grammar_loading"):
        assert list(load_grammars(["python", "go"])) == ["python"]
    assert "go grammar" in caplog.text
    assert grammar_version("go") == "unknown"


def test_python_grammar_required(monkeypatch):
    monkeypatch.setitem(sys.modules, "tree_sitter_python", None)
    with pytest.raises(ImportError, match="python"):
        load_grammars(["python"])
