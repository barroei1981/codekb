"""Space history: one write-once point per successful analysis or refresh, read back as a trend.

Points live at ``spaces/{space_id}/history/{completed_at}-{run_id}.json`` in the KB bucket, so
deleting a space's prefix deletes its history with it. History is not correctness state: a point
that cannot be written is logged and the run still ends READY.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
from functools import cached_property
from typing import Any

from ..core.logging_utils import get_logger
from ..core.models import KnowledgeBase
from ..persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError
from ..persistence.knowledge_base_manager import KnowledgeBaseManager

logger = get_logger(__name__)

SCHEMA_VERSION = 1
_KEY_TIME_FORMAT = "%Y%m%dT%H%M%SZ"
_LIST_PAGE_SIZE = 1000
_TREND_FIELDS = (
    "time",
    "commit",
    "components_by_type",
    "components_by_language",
    "files",
    "lines",
    "call_graph_entries",
    "run_kind",
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _prefix(space_id: str) -> str:
    return f"spaces/{space_id}/history/"


class SpaceHistory:
    """Appends and reads the size points of one space."""

    def __init__(
        self, kb_manager: KnowledgeBaseManager, *, clock: Callable[[], datetime] = _utcnow
    ) -> None:
        self._kb_manager = kb_manager
        self._clock = clock

    @cached_property
    def _store(self) -> ConditionalObjectStore:
        """Built on first use: the bucket it needs is not configured in every unit-test service."""
        return ConditionalObjectStore(self._kb_manager.s3_client, self._kb_manager._get_s3_bucket())

    def append(
        self,
        space_id: str,
        run_kind: str,
        run_id: str,
        knowledge_base: KnowledgeBase,
        statistics: dict[str, Any],
        commit: str | None,
    ) -> None:
        """Write the point of a run that just ended READY; never raises."""
        try:
            completed_at = self._clock()
            point = {
                "schema_version": SCHEMA_VERSION,
                "time": completed_at.isoformat(),
                "run_id": run_id,
                "run_kind": run_kind,
                "commit": commit,
                "components_by_type": dict(
                    Counter(component.type.value for component in knowledge_base.components)
                ),
                "components_by_language": dict(
                    Counter(component.language for component in knowledge_base.components)
                ),
                "files": knowledge_base.analysis_metadata.get("files_analyzed", 0),
                "lines": statistics.get("total_lines", 0),
                "call_graph_entries": statistics.get("call_graph_entries", 0),
            }
            key = f"{_prefix(space_id)}{completed_at.strftime(_KEY_TIME_FORMAT)}-{run_id}.json"
            created = self._store.create_json(key, point) is not None
        except Exception as error:
            logger.error(
                "history point not written",
                extra={"space_id": space_id, "run_kind": run_kind, "error": str(error)},
            )
            return
        logger.info(
            "history point written" if created else "history point already written",
            extra={
                "space_id": space_id,
                "run_kind": run_kind,
                "component_count": knowledge_base.get_component_count(),
            },
        )

    def points(self, space_id: str, limit: int) -> list[dict[str, Any]]:
        """The newest ``limit`` points of the space, oldest first."""
        keys = self._all_keys(space_id)[-limit:]
        points = [point for point in map(self._read_point, keys) if point is not None]
        points.sort(key=lambda point: point["time"])
        return points

    def _all_keys(self, space_id: str) -> list[str]:
        prefix = _prefix(space_id)
        keys: list[str] = []
        while True:
            page = self._store.list_keys(
                prefix, start_after=keys[-1] if keys else None, limit=_LIST_PAGE_SIZE
            )
            keys.extend(page)
            if len(page) < _LIST_PAGE_SIZE:
                return keys

    def _read_point(self, key: str) -> dict[str, Any] | None:
        try:
            stored = self._store.read_json(key)
            if stored is None:
                return None
            body, _ = stored
            return {field: body[field] for field in _TREND_FIELDS}
        except (ConditionalStoreError, KeyError, TypeError) as error:
            logger.warning("history point skipped", extra={"key": key, "error": str(error)})
            return None
