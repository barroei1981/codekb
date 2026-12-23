"""The summarization estimate counts what the first index would send to the model, without a model."""

import math
from pathlib import Path

import boto3
import botocore.session
import pytest

from src.analysis.summarization_estimate import EstimateSettings, estimate_summarization
from test.config_reload_support import set_env_and_reload_config

PYTHON_CHAIN = (
    "def leaf():\n"
    "    return 1\n"
    "\n"
    "\n"
    "def middle():\n"
    "    return leaf() + 1\n"
    "\n"
    "\n"
    "def top():\n"
    "    return middle() + 1\n"
)
LEAF_SOURCE = "def leaf():\n    return 1"
MIDDLE_SOURCE = "def middle():\n    return leaf() + 1"
TOP_SOURCE = "def top():\n    return middle() + 1"


def settings(**changes) -> EstimateSettings:
    values = {
        "tokens_per_description": 100,
        "descriptions_per_function": 1.0,
        "chars_per_token": 4.0,
        "tokens_per_word": 2,
        "prompt_overhead_tokens": 50,
        "batch_size": 20,
        "batch_depth_threshold": 1,
        **changes,
    }
    return EstimateSettings(**values)


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "chain.py").write_text(PYTHON_CHAIN, encoding="utf-8")
    return root


def test_counts_files_functions_requests_and_tokens(repository):
    report = estimate_summarization(repository, settings())

    assert report.files_analyzed == 1
    assert report.functions == 3
    # top is deeper than the batch threshold and is asked alone; leaf and middle sit at depths
    # 0 and 1, and each depth is batched on its own.
    assert report.requests == 3
    source_tokens = sum(math.ceil(len(src) / 4) for src in (LEAF_SOURCE, MIDDLE_SOURCE, TOP_SOURCE))
    assert report.input_tokens == source_tokens + 3 * 50
    assert report.output_tokens == 3 * 100


def test_a_batch_holds_batch_size_functions_of_one_depth(tmp_path):
    root = tmp_path / "wide"
    root.mkdir()
    (root / "many.py").write_text(
        "".join(f"def function_{index}():\n    return {index}\n\n\n" for index in range(5)),
        encoding="utf-8",
    )

    report = estimate_summarization(root, settings(batch_size=2))

    assert report.functions == 5
    assert report.requests == 3


def test_descriptions_per_function_scale_the_output(repository):
    report = estimate_summarization(repository, settings(descriptions_per_function=2.0))

    assert report.output_tokens == 3 * 2 * 100


def test_words_are_the_input_basis_when_no_characters_per_token_is_set(repository):
    report = estimate_summarization(repository, settings(chars_per_token=None))

    source_words = sum(len(src.split()) for src in (LEAF_SOURCE, MIDDLE_SOURCE, TOP_SOURCE))
    assert report.input_tokens == source_words * 2 + 3 * 50


def test_excluded_directories_are_not_scanned(repository):
    ignored = repository / "node_modules" / "dependency"
    ignored.mkdir(parents=True)
    (ignored / "index.js").write_text("function ignored() { return 1; }\n", encoding="utf-8")

    report = estimate_summarization(repository, settings())

    assert report.files_analyzed == 1
    assert report.functions == 3


def write_function(path: Path, name: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"def {name}():\n    return 1\n", encoding="utf-8")


def test_codekbignore_excludes_what_a_first_analysis_excludes(repository):
    write_function(repository / "generated" / "client.py", "generated_client")
    (repository / ".codekbignore").write_text("generated/\n", encoding="utf-8")

    report = estimate_summarization(repository, settings())

    assert report.files_analyzed == 1
    assert report.functions == 3


def test_codekbignore_negation_keeps_a_file_under_an_excluded_directory(repository):
    write_function(repository / "generated" / "client.py", "generated_client")
    write_function(repository / "generated" / "keep.py", "generated_keep")
    (repository / ".codekbignore").write_text(
        "generated/**\n!generated/keep.py\n", encoding="utf-8"
    )

    report = estimate_summarization(repository, settings())

    assert report.files_analyzed == 2
    assert report.functions == 4


def test_a_tree_with_no_supported_source_estimates_zero(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    (root / "notes.txt").write_text("nothing to parse\n", encoding="utf-8")

    report = estimate_summarization(root, settings())

    assert (report.files_analyzed, report.functions, report.requests) == (0, 0, 0)
    assert (report.input_tokens, report.output_tokens) == (0, 0)


def test_runs_with_no_aws_client_available(repository, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("the estimate must not build an AWS client")

    monkeypatch.setattr(boto3, "client", refuse)
    monkeypatch.setattr(boto3, "resource", refuse)
    monkeypatch.setattr(botocore.session.Session, "create_client", refuse)

    assert estimate_summarization(repository, settings()).functions == 3


DOCUMENT = "# Design\n\n## Storage\n\nOrders are kept in a table.\n"


def test_document_descriptions_are_counted_one_request_each(repository):
    without = estimate_summarization(repository, settings())
    (repository / "docs").mkdir()
    (repository / "docs" / "design.md").write_text(DOCUMENT, encoding="utf-8")

    report = estimate_summarization(repository, settings())

    assert report.documents > 0
    assert report.functions == without.functions
    assert report.requests == without.requests + report.documents
    assert report.input_tokens > without.input_tokens + report.documents * 50
    assert report.output_tokens == without.output_tokens + report.documents * 100


def test_documents_are_not_counted_when_they_are_not_summarized(repository, monkeypatch):
    (repository / "docs").mkdir()
    (repository / "docs" / "design.md").write_text(DOCUMENT, encoding="utf-8")
    set_env_and_reload_config(monkeypatch, "CODEKB_DOCUMENT_SUMMARIZE", "false")

    report = estimate_summarization(repository, settings())

    assert (report.documents, report.requests) == (0, 3)
