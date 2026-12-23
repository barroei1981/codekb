"""Reads the audit log: filters entries and pages through them newest first (IFACE-11).

Entries are stored one object per entry under a UTC-day prefix, so a query walks the days from
the end of the range backwards. A page is bounded by a number of days and of keys read; when a
bound is hit before the page is full, the partial page carries a cursor that resumes the walk.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Final

from ..persistence.audit_store import AuditStore
from .audit_log import AuditEntry

logger = logging.getLogger(__name__)

SPACE_OBJECT_TYPES: Final = frozenset({"space", "settings"})
DEFAULT_MAX_KEYS: Final = 5000
# Sorts after every entry key of a day, which all continue with digits: "nothing of this day seen yet".
DAY_START_MARKER: Final = "~"
_DAY_LIST_LIMIT: Final = 1_000_000


@dataclass(frozen=True)
class AuditFilter:
    space: str | None
    user: str | None
    action: str | None
    start: datetime
    end: datetime


def day_start_position(day: date) -> str:
    return AuditStore.day_prefix(day) + DAY_START_MARKER


def encode_cursor(day: date, after_key: str) -> str:
    payload = json.dumps({"day": day.isoformat(), "after": after_key}).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(cursor: str, start: datetime, end: datetime) -> tuple[date, str]:
    """The day and last key a cursor names. Raises ValueError unless it stays inside the range."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        day_text, after_key = payload["day"], payload["after"]
    except (binascii.Error, KeyError, TypeError, UnicodeError, ValueError) as error:
        raise ValueError("malformed cursor") from error
    if not isinstance(day_text, str) or not isinstance(after_key, str):
        raise ValueError("malformed cursor")
    day = date.fromisoformat(day_text)
    if not _utc_date(start) <= day <= _utc_date(end):
        raise ValueError("cursor outside the time range")
    if not after_key.startswith(AuditStore.day_prefix(day)):
        raise ValueError("cursor key outside its day")
    return day, after_key


def _utc_date(moment: datetime) -> date:
    return moment.astimezone(timezone.utc).date()


@dataclass
class _Scan:
    """What one query has done so far, and where to resume if it stopped early."""

    days_scanned: int = 0
    keys_read: int = 0
    matches: list[tuple[dict[str, Any], date, str]] = field(default_factory=list)
    resume: tuple[date, str] | None = None


class AuditQueryService:
    """Filtered, newest-first reads of the audit entries."""

    def __init__(self, store: AuditStore, max_days: int, max_keys: int = DEFAULT_MAX_KEYS) -> None:
        self._store = store
        self._max_days = max_days
        self._max_keys = max_keys

    def query(
        self, flt: AuditFilter, cursor: str | None, limit: int
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Up to limit matching entries, newest first, and the cursor for the next page.

        Raises ValueError for a cursor outside the filter's range.
        """
        scan = self._walk_days(flt, self._first_position(flt, cursor), limit)
        page = scan.matches[:limit]
        logger.info(
            "audit query",
            extra={
                "days_scanned": scan.days_scanned,
                "keys_read": scan.keys_read,
                "returned": len(page),
            },
        )
        entries = [body for body, _, _ in page]
        if len(scan.matches) > limit:
            _, last_day, last_key = page[-1]
            return entries, encode_cursor(last_day, last_key)
        return entries, None if scan.resume is None else encode_cursor(*scan.resume)

    def _first_position(self, flt: AuditFilter, cursor: str | None) -> tuple[date, str]:
        if cursor is None:
            end_day = _utc_date(flt.end)
            return end_day, day_start_position(end_day)
        return decode_cursor(cursor, flt.start, flt.end)

    def _walk_days(self, flt: AuditFilter, first: tuple[date, str], limit: int) -> _Scan:
        """Scan from first back to the start of the range; one match beyond limit proves a next page."""
        scan = _Scan()
        day, after = first
        while day >= _utc_date(flt.start):
            if scan.days_scanned >= self._max_days:
                scan.resume = (day, day_start_position(day))
                break
            scan.days_scanned += 1
            if not self._scan_day(day, after, flt, limit, scan):
                break
            day -= timedelta(days=1)
            after = day_start_position(day)
        return scan

    def _scan_day(self, day: date, after: str, flt: AuditFilter, limit: int, scan: _Scan) -> bool:
        """Read the day's keys below after, newest first. False when the scan has to stop."""
        position = after
        for key in self._list_day_newest_first(day):
            if key >= after:
                continue
            if scan.keys_read >= self._max_keys:
                scan.resume = (day, position)
                return False
            body = self._matching_body(key, flt)
            position = key
            scan.keys_read += 1
            if body is not None:
                scan.matches.append((body, day, key))
                if len(scan.matches) > limit:
                    return False
        return True

    def _list_day_newest_first(self, day: date) -> list[str]:
        return sorted(self._store.list_day(day, None, _DAY_LIST_LIMIT), reverse=True)

    def _matching_body(self, key: str, flt: AuditFilter) -> dict[str, Any] | None:
        body = self._store.read(key)
        if body is None:
            return None
        try:
            entry = AuditEntry.from_json(body)
            if entry.time.tzinfo is None:
                raise ValueError("entry time without a timezone")
            matches = _matches(entry, flt)
        except (KeyError, TypeError, ValueError):
            logger.warning("audit entry skipped", extra={"key": key})
            return None
        return body if matches else None


def _matches(entry: AuditEntry, flt: AuditFilter) -> bool:
    if not flt.start <= entry.time <= flt.end:
        return False
    if flt.space is not None and not (
        entry.object_type in SPACE_OBJECT_TYPES and entry.object_id == flt.space
    ):
        return False
    if flt.user is not None and entry.actor.subject != flt.user:
        return False
    return flt.action is None or entry.action == flt.action
