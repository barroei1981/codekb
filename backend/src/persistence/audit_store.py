"""Write-once audit entries in the KB bucket.

One object per entry under ``audit/{yyyy}/{mm}/{dd}/``, created with If-None-Match so an
entry can never be replaced. The key carries a time and a random id and no identity (ADR-2).
There is deliberately no update here, and a whole day is the only thing that can be deleted:
only the retention job may remove entries.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Final

from .conditional_store import ConditionalObjectStore, ConditionalStoreError

AUDIT_PREFIX: Final = "audit/"
_MAX_ENTRIES_PER_DAY: Final = 10_000_000


class AuditStore:
    """Creates, lists and reads audit entry objects."""

    def __init__(self, store: ConditionalObjectStore) -> None:
        self._store = store

    @staticmethod
    def day_prefix(day: date) -> str:
        return f"{AUDIT_PREFIX}{day:%Y/%m/%d}/"

    @classmethod
    def entry_key(cls, key_time: datetime, entry_id: str) -> str:
        utc_time = key_time.astimezone(timezone.utc)
        return f"{cls.day_prefix(utc_time.date())}{utc_time:%H%M%S%f}Z-{entry_id}.json"

    def put(self, key_time: datetime, entry_id: str, body: dict[str, Any]) -> None:
        """Create the entry. An existing key is success only when its body is identical.

        The client retries a write whose answer was lost, so a 412 can mean the first
        attempt did land; any other existing body is never overwritten.
        """
        key = self.entry_key(key_time, entry_id)
        if self._store.create_json(key, body) is not None:
            return
        existing = self.read(key)
        if existing != body:
            raise ConditionalStoreError(f"audit entry exists: {key}")

    def list_day(self, day: date, start_after: str | None, limit: int) -> list[str]:
        """Keys of one UTC day in time order, after ``start_after`` when given."""
        return self._store.list_keys(self.day_prefix(day), start_after, limit)

    def read(self, key: str) -> dict[str, Any] | None:
        stored = self._store.read_json(key)
        return None if stored is None else stored[0]

    def days_before(self, cutoff: date) -> list[date]:
        """The days that hold entries and fall before cutoff, oldest first."""
        days: list[date] = []
        for year_prefix in self._store.list_child_prefixes(AUDIT_PREFIX):
            year = _last_segment(year_prefix)
            if year > cutoff.year:
                break
            for month_prefix in self._store.list_child_prefixes(year_prefix):
                month = _last_segment(month_prefix)
                if (year, month) > (cutoff.year, cutoff.month):
                    break
                for day_prefix in self._store.list_child_prefixes(month_prefix):
                    day = date(year, month, _last_segment(day_prefix))
                    if day < cutoff:
                        days.append(day)
        return days

    def delete_day(self, day: date) -> tuple[int, int]:
        """Delete every entry of the day; returns how many were deleted and how many were refused."""
        keys = self._store.list_keys(self.day_prefix(day), limit=_MAX_ENTRIES_PER_DAY)
        refused = self._store.delete_keys(keys)
        return len(keys) - len(refused), len(refused)


def _last_segment(prefix: str) -> int:
    return int(prefix.rstrip("/").rsplit("/", 1)[1])
