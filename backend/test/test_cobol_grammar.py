"""The COBOL grammar is read from disk; without it COBOL is skipped and nothing downloads."""

import logging
import socket

import pytest
import tree_sitter_language_pack

from src.core import cobol_grammar
from src.core.file_utils import FileScanner
from src.core.grammar_loading import load_grammars
from test.cobol_support import require_cobol_grammar


@pytest.fixture
def no_network(monkeypatch) -> list:
    attempts: list = []

    def refuse(self, address):
        attempts.append(address)
        raise OSError("no network in this test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    return attempts


def test_missing_grammar_disables_cobol_without_network(tmp_path, monkeypatch, caplog, no_network):
    for name in ("LIBS_DIR", "CACHE_DIR"):
        directory = tmp_path / name
        directory.mkdir()
        monkeypatch.setenv(f"TREE_SITTER_LANGUAGE_PACK_{name}", str(directory))
    source = tmp_path / "source"
    source.mkdir()
    (source / "a.cbl").write_text("       IDENTIFICATION DIVISION.\n")

    with caplog.at_level(logging.WARNING):
        grammars = load_grammars(["python", "cobol"])
    scanner = FileScanner()
    scanner.set_available_languages(set(grammars))
    discovered = scanner.scan_directory(source)

    assert set(grammars) == {"python"}
    assert any(
        record.levelno == logging.WARNING and str(tmp_path / "LIBS_DIR") in record.getMessage()
        for record in caplog.records
    )
    assert discovered == []
    assert scanner.skipped_files == {"cobol": 1}
    assert no_network == []


def test_adapter_never_calls_get_language(monkeypatch, no_network):
    require_cobol_grammar()

    def downloading_call(name):
        pytest.fail(f"get_language({name!r}) downloads on a cache miss")

    monkeypatch.setattr(tree_sitter_language_pack, "get_language", downloading_call)

    assert set(load_grammars(["cobol"])) == {"cobol"}
    assert cobol_grammar.language() is not None
    assert no_network == []
