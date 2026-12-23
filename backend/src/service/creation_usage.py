"""The tokens a first analysis has spent, recorded in its status while it runs and however it ends.

``token_usage.space_creation`` is the record callers read. ``usage_stages`` keeps the same tokens
by stage, so that a run resumed after a kill keeps what it does not repeat.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ..core.token_usage import TokenUsage, operation_usage, workload_record

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

# The order the stages are listed in the record; earlier runs follow them.
USAGE_STAGES = ("summarization", "business_context")


def summarizer_part(summarizer: Any) -> dict[str, Any]:
    """The summarizer's tokens and settings so far, as a part for ``operation_usage``."""
    return {
        "token_usage": summarizer.token_usage.to_dict(),
        "llm_workload": workload_record(
            summarizer._llm, summarizer.token_usage, summarizer._bedrock_region
        ),
    }


def recorded_stages(facade: "CodeKBService", space_id: str) -> dict[str, Any]:
    return dict((facade._read_status(space_id) or {}).get("usage_stages") or {})


def set_aside(stages: dict[str, Any], stage: str) -> None:
    """Rename a stage so that running it again adds to its usage instead of replacing it."""
    if stage in stages:
        stages[f"earlier {len(stages)} {stage}"] = stages.pop(stage)


def usage_fields(facade: "CodeKBService", space_id: str, stages: dict[str, Any]) -> dict[str, Any]:
    """The status fields that record the tokens of ``stages``; empty for none."""

    def stage_order(stage: str) -> int:
        return USAGE_STAGES.index(stage) if stage in USAGE_STAGES else len(USAGE_STAGES)

    record = operation_usage(stages[stage] for stage in sorted(stages, key=stage_order))
    if not record:
        return {}
    record["generated_at"] = datetime.now(timezone.utc).isoformat()
    recorded = (facade._read_status(space_id) or {}).get("token_usage") or {}
    return {
        "token_usage": {**recorded, "space_creation": record},
        "usage_stages": dict(stages),
    }


def record_usage(facade: "CodeKBService", space_id: str, stages: dict[str, Any]) -> None:
    fields = usage_fields(facade, space_id, stages)
    if fields:
        status = facade._read_status(space_id) or {}
        facade._write_status(space_id, {**status, **fields})


def record_interrupted_usage(
    facade: "CodeKBService", space_id: str, summarized: TokenUsage
) -> None:
    """Record what an interrupted run had spent, before deciding what becomes of it.

    ``summarized`` is from its batch records, written more often than its status.
    """
    stages = recorded_stages(facade, space_id)
    part = stages.get("summarization", {})
    totals = summarized.totals()
    if totals["total"] > TokenUsage.from_dict(part.get("token_usage")).totals()["total"]:
        stages["summarization"] = {"token_usage": summarized.to_dict()}
        if workload := part.get("llm_workload"):
            stages["summarization"]["llm_workload"] = {**workload, **totals}
    record_usage(facade, space_id, stages)


def set_recorded_usage_aside(facade: "CodeKBService", space_id: str) -> None:
    """Keep the usage of a run that starts over apart from what it is about to record."""
    stages = recorded_stages(facade, space_id)
    for stage in [name for name in stages if name in USAGE_STAGES]:
        set_aside(stages, stage)
    record_usage(facade, space_id, stages)
