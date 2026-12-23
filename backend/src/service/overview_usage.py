"""The tokens of one overview run, written while it runs so that a kill or a failure keeps them."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ..core.token_usage import operation_usage

if TYPE_CHECKING:
    from .codekb_service import CodeKBService


class OverviewRunUsage:
    """Folds this run into the usage recorded before it, so each write replaces the last one."""

    def __init__(self, facade: "CodeKBService", operation: str, record: dict[str, Any]) -> None:
        """``record`` is the space status or hyperspace config as the run found it."""
        self._facade = facade
        self._operation = operation
        self._prior = (record.get("token_usage") or {}).get(operation) or {}

    def fields(self, record: dict[str, Any], stats: dict[str, Any]) -> dict[str, Any]:
        """The fields of ``record`` that hold this run's usage; empty when there is none."""
        run_usage = operation_usage([stats])
        if not run_usage:
            return {}
        usage = self._facade._record_recurring_usage(
            self._prior,
            run_usage,
            trigger="manual" if self._prior.get("generation_count") else "initial",
            extra={"documents": stats.get("generated", 0)},
        )
        recorded = record.get("token_usage") or {}
        return {
            "token_usage": {**recorded, self._operation: usage},
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
