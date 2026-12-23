"""Offline estimate of what the first-index summarization of a source tree would send to the model.

The tree is parsed the way a first analysis parses it (same scanner, same exclusions, same call
graph), and the summarizer's own batching rules turn the call depths into a request count. No model
is called and no AWS client is built.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from ..catalog.component_catalog import ComponentCatalog
from ..core.codekb_ignore import ignore_set_for_space
from ..core.language_patterns import language_patterns_for_space
from ..core.logging_utils import get_logger
from ..core.models import Component, ComponentType
from ..flow.flow_analyzer import FlowAnalyzer
from ..vector.document_summarizer import described_components
from .code_analyzer import CodeAnalyzer

logger = get_logger(__name__)

_SUMMARIZED_TYPES = (ComponentType.FUNCTION, ComponentType.METHOD)
_ESTIMATE_SPACE_ID = "estimate"


@dataclass(frozen=True)
class EstimateSettings:
    """The assumptions behind an estimate; ``chars_per_token`` of None counts words instead."""

    tokens_per_description: int
    descriptions_per_function: float
    chars_per_token: float | None
    tokens_per_word: int
    prompt_overhead_tokens: int
    batch_size: int
    batch_depth_threshold: int


@dataclass(frozen=True)
class EstimateReport:
    files_analyzed: int
    functions: int
    requests: int
    input_tokens: int
    output_tokens: int
    documents: int


def estimate_summarization(directory: Path, settings: EstimateSettings) -> EstimateReport:
    """Parse ``directory`` and estimate the requests and tokens of summarizing it."""
    catalog = ComponentCatalog(None)
    analyzer = CodeAnalyzer(catalog, exclude_patterns=ignore_set_for_space({}, directory))
    analyzer._file_scanner.set_language_patterns(language_patterns_for_space({}), directory)
    knowledge_base = analyzer.analyze_directory(directory, _ESTIMATE_SPACE_ID)
    flow_analyzer = FlowAnalyzer(catalog)
    flow_analyzer.build_call_graph(
        knowledge_base.components, tree_cache=analyzer.take_parsed_trees()
    )
    call_depths = flow_analyzer.get_call_depths()
    functions = [
        component
        for component in knowledge_base.components
        if component.type in _SUMMARIZED_TYPES and component.id in call_depths
    ]
    documents = described_components(knowledge_base.components)
    requests = _request_count(Counter(call_depths[function.id] for function in functions), settings)
    # Each document section and API operation is described by a request of its own.
    requests += len(documents)
    source_tokens = _source_tokens(functions + documents, settings) + sum(
        _tokens_of(document.attributes.signature or "", settings) for document in documents
    )
    return EstimateReport(
        files_analyzed=knowledge_base.analysis_metadata["files_analyzed"],
        functions=len(functions),
        requests=requests,
        input_tokens=source_tokens + requests * settings.prompt_overhead_tokens,
        output_tokens=math.ceil(
            (len(functions) * settings.descriptions_per_function + len(documents))
            * settings.tokens_per_description
        ),
        documents=len(documents),
    )


def _request_count(functions_per_depth: Counter[int], settings: EstimateSettings) -> int:
    """Functions deeper than the threshold are asked one by one; each shallower depth is batched."""
    requests = 0
    for depth, count in functions_per_depth.items():
        if depth > settings.batch_depth_threshold:
            requests += count
        else:
            requests += math.ceil(count / settings.batch_size)
    return requests


def _source_tokens(functions: list[Component], settings: EstimateSettings) -> int:
    functions_by_file: dict[Path, list[Component]] = {}
    for function in functions:
        functions_by_file.setdefault(function.file_path, []).append(function)
    total = 0
    for file_path, file_functions in functions_by_file.items():
        try:
            lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as error:
            logger.warning("estimate skipped an unreadable file: %s", type(error).__name__)
            continue
        for function in file_functions:
            source = "\n".join(lines[function.line_number - 1 : function.end_line_number])
            total += _tokens_of(source, settings)
    return total


def _tokens_of(source: str, settings: EstimateSettings) -> int:
    return text_tokens(source, settings.chars_per_token, settings.tokens_per_word)


def text_tokens(text: str, chars_per_token: float | None, tokens_per_word: int) -> int:
    """The estimated tokens of ``text``; ``chars_per_token`` of None counts words instead."""
    if chars_per_token is None:
        return len(text.split()) * tokens_per_word
    return math.ceil(len(text) / chars_per_token)
