"""Change impact and document link tools — delegate to CodeKBService."""

import asyncio
import json
from typing import Any

from mcp.server.fastmcp import Context

from ...core.models import SPACE_SEP
from ...core.prompt_spotlighting import wrap_external, wrap_external_fields
from ...service.codekb_service import CodeKBService
from ...service.insight_queries import MAX_DIFF_BYTES, ImpactRequest
from .common import gate_space_read, parse_component_input, with_error_handling


@with_error_handling
async def impact_of_change(
    targets: str,
    diff: str = "",
    max_depth: int = 10,
    raw_output: bool = False,
    ctx: Context = None,
) -> str:
    """List what depends on a change: direct and indirect callers, how each is reached and
    the entry points they belong to. Use it before merging a change.

    Every link is inferred from names in the source and none is proven. Read the "not examined"
    part of the answer before concluding that something is unaffected.

    Args:
        targets: Comma-separated. Each is 'space_id::component', 'space_id::path/to/file', or a
                 bare 'space_id' to apply the diff to that space.
        diff: Unified diff of the change, paths relative to the repository root.
        max_depth: How many levels of callers to walk (1-50).
        raw_output: If True, returns the report as JSON; if False, human-readable.
    """
    if len(diff.encode("utf-8")) > MAX_DIFF_BYTES:
        return "impact_of_change failed: the diff is larger than 2 MB."
    items = [item.strip() for item in targets.split(",") if item.strip()]
    space_ids = list(dict.fromkeys(item.split(SPACE_SEP, 1)[0] for item in items))
    if not space_ids:
        return "impact_of_change failed: name at least one space, component or file in targets."
    for space_id in space_ids:
        await asyncio.to_thread(gate_space_read, ctx, space_id)
    request = ImpactRequest(
        components=[item for item in items if SPACE_SEP in item] or None,
        diff=diff or None,
        max_depth=max_depth,
    )
    insight = CodeKBService.instance().insight
    if len(space_ids) == 1:
        report = await asyncio.to_thread(insight.impact, space_ids[0], request)
    else:
        report = await asyncio.to_thread(insight.impact_across, space_ids, request, 0)
    if raw_output:
        return json.dumps(wrap_external_fields(report))
    return _format_impact(report)


@with_error_handling
async def related_documents(component: str, ctx: Context = None) -> str:
    """List the design documents, ADRs and API operations linked to a component, or the code a
    document component is about.

    A link is a match of a name or of a route in the text, not a verified fact; `ambiguous`
    means that other candidates matched too.

    Args:
        component: 'space_id::component', 'space_id::path/to/file' or a document component id.
    """
    space_id, name = parse_component_input(component)
    await asyncio.to_thread(gate_space_read, ctx, space_id)
    links = await asyncio.to_thread(CodeKBService.instance().insight.document_links, space_id, name)
    if links is None:
        return f"Component '{name}' not found."
    note = " The source could not be read, so the list may be incomplete."
    heading = f"Linked by name or route, not verified.{note * links.source_unavailable}"
    if not links.items:
        return f"{heading}\nNo link found. That does not prove that no document covers it."
    return f"{heading}\n{wrap_external(json.dumps(links.items, indent=2))}"


def _format_impact(report: dict[str, Any]) -> str:
    """The report as text; names and paths come from the repository, so they are fenced."""
    lines = [f"Targets: {len(report['targets'])}"]
    for target in report["targets"]:
        if target.get("not_found"):
            lines.append(f"  {target['component']}  NOT FOUND")
            continue
        note = "  [shared name: callers may be missing or wrong]" * target["name_ambiguous"]
        lines.append(f"  {target['component']} (by {', '.join(target['matched_by'])}){note}")
    lines.append(f"Affected: {len(report['affected'])}")
    for entry in report["affected"]:
        note = "  [uncertain: shared name]" * entry["name_ambiguous"]
        lines.append(f"  depth {entry['depth']}: {entry['component']}{note}")
        lines.append(f"    reaches: {' -> '.join(entry['path'])}")
        if entry["flows"]:
            lines.append(f"    entry points: {', '.join(entry['flows'])}")
    lines.append("Not examined:")
    lines.extend(
        f"  {key}: {json.dumps(value)}" for key, value in report["not_examined"].items() if value
    )
    if report["omitted_spaces"]:
        lines.append(f"  omitted_spaces: {report['omitted_spaces']}")
    if report["truncated"]:
        lines.append("The list of affected components is truncated.")
    notes = "\n".join(f"- {sentence}" for sentence in report["limitations"])
    listing = "\n".join(lines)
    return f"Change impact. Inferred, not proven:\n{notes}\n{wrap_external(listing)}"
