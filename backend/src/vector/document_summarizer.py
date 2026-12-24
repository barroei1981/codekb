"""Describes document sections and API operations, which are not in the call graph.

The calls go through the run's summarizer, so they share its model, guardrail, token budget,
circuit breaker and usage record.
"""

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from ..core.config import get_config
from ..core.logging_utils import get_logger
from ..core.models import Component, ComponentType
from ..core.token_usage import workload_record

logger = get_logger(__name__)

_DESCRIBED_TYPES = (ComponentType.DOCUMENT, ComponentType.API_SPEC)
PROMPT = (
    "Describe what this design document section or API operation specifies, in two sentences."
)


def described_components(
    components: Iterable[Component], targets: set[str] | None = None
) -> list[Component]:
    """The sections and operations to describe; a file stands for itself only without them."""
    if not get_config("analysis.documents.summarize", True):
        return []
    documents = [c for c in components if c.type in _DESCRIBED_TYPES]
    with_parts = {c.parent_component for c in documents}
    return [
        c for c in documents if c.id not in with_parts and (targets is None or c.id in targets)
    ]


def summarize_documents(
    summarizer: Any,
    components: list[Component],
    source_root: Path,
    index: Callable[[str, str], Any],
    stats: dict[str, Any],
    targets: set[str] | None = None,
) -> None:
    """Index a description of each document component and add the outcome to ``stats``.

    A component whose description fails is left without one and counted; the run goes on.
    """
    pending = described_components(components, targets)
    if not pending:
        return

    def describe(component: Component) -> bool:
        if summarizer._should_stop_between_reports():
            return False
        try:
            path = Path(component.file_path)
            if not path.is_absolute():
                path = source_root / path
            lines = path.read_text(errors="replace").splitlines()
            text = "\n".join(lines[component.line_number - 1 : component.end_line_number])
            description, _ = summarizer._call_bedrock(
                PROMPT, f"{component.attributes.signature}\n\n{text}"
            )
            index(component.id, description.strip())
        except Exception as e:
            logger.warning(
                "document not described",
                extra={"component_id": component.id, "error_type": type(e).__name__},
            )
            return False
        with summarizer._lock:
            summarizer._description_cache[component.id] = description.strip()
            summarizer._indexed_cache.add(component.id)
        return True

    with ThreadPoolExecutor(max_workers=summarizer._concurrency) as pool:
        described = sum(pool.map(describe, pending))
    if summarizer._stop_reason:
        stats["stopped_early"] = summarizer._stop_reason
    stats["documents_described"] = described
    stats["documents_failed"] = len(pending) - described
    stats["token_usage"] = summarizer.token_usage.to_dict()
    stats["llm_workload"] = workload_record(
        summarizer._llm, summarizer.token_usage, summarizer._bedrock_region
    )
    logger.info(
        "documents described",
        extra={"described": described, "failed": len(pending) - described},
    )
