"""Scheduled refreshes: a space's schedule, the index the scheduler reads, and the slots it claims.

Every replica runs the scheduler tick. A slot is a moment a refresh is due; the replica that
creates the slot record is the only one that starts that refresh.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError

from ..core.config import get_positive_int
from .audit_completion import AuditedChange, activated
from .audit_log import AuditActor, safe_text
from .errors import (
    AuditUnavailableError,
    PipelineCapacityError,
    ServiceError,
    SpaceBusyError,
    SpaceNotFoundError,
)
from .space_lock import current_replica_id

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
INDEX_PREFIX = "schedules/"
SLOT_TIME_FORMAT = "%Y%m%dT%H%MZ"
SCHEDULER_ACTOR = AuditActor(subject="system:scheduler", auth_mode="system")
_MAX_STATUS_WRITE_ATTEMPTS = 3


def index_key(space_id: str) -> str:
    return f"{INDEX_PREFIX}{space_id}.json"


def _slot_prefix(space_id: str) -> str:
    return f"spaces/{space_id}/schedule-slots/"


@dataclass(frozen=True)
class RefreshSchedule:
    """When a space is refreshed: every day, or every week on one weekday (Monday is 0), in UTC."""

    frequency: str
    time_utc: str
    weekday: int | None
    set_by: str | None
    set_at: str

    def to_json(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "frequency": self.frequency,
            "time_utc": self.time_utc,
            "set_by": self.set_by,
            "set_at": self.set_at,
        }
        if self.weekday is not None:
            body["weekday"] = self.weekday
        return body

    def due_slots(self, since: datetime, until: datetime) -> list[datetime]:
        """The slot moments after ``since`` up to and including ``until``, oldest first."""
        hour, minute = (int(part) for part in self.time_utc.split(":"))
        slots = []
        for offset in range((until.date() - since.date()).days + 1):
            day = since.date() + timedelta(days=offset)
            if self.frequency == "weekly" and day.weekday() != self.weekday:
                continue
            slot = datetime.combine(day, time(hour, minute), tzinfo=timezone.utc)
            if since < slot <= until:
                slots.append(slot)
        return slots


class ScheduleStore:
    """Reads and writes the schedule field of a space's status and the index entry beside it."""

    def __init__(self, facade: "CodeKBService") -> None:
        self._facade = facade

    def set(self, space_id: str, schedule: RefreshSchedule, set_by_sub: str | None) -> None:
        """Store the schedule. Raises SpaceNotFoundError, ServiceError (400, 409) or SpaceBusyError."""
        status = self._facade._read_status(space_id)
        if status is None:
            raise SpaceNotFoundError(space_id)
        if not status.get("git_url"):
            raise ServiceError("Scheduled refresh needs a Git-sourced space.", status_code=400)
        with self._facade.space_lock.hold(space_id, "settings"):
            self._change_status(
                space_id, lambda current: {**current, "refresh_schedule": schedule.to_json()}
            )
            body = {
                "schema_version": SCHEMA_VERSION,
                "space_id": space_id,
                "frequency": schedule.frequency,
                "time_utc": schedule.time_utc,
                "weekday": schedule.weekday,
                "set_by_sub": set_by_sub,
                "updated_at": schedule.set_at,
            }
            self._facade.space_lock.store.put_json(index_key(space_id), body)

    def remove(self, space_id: str) -> None:
        """Drop the schedule of a space; nothing happens when it has none."""
        status = self._facade._read_status(space_id)
        if status is not None and "refresh_schedule" in status:
            with self._facade.space_lock.hold(space_id, "settings"):
                self._change_status(
                    space_id,
                    lambda current: {k: v for k, v in current.items() if k != "refresh_schedule"},
                )
        self._facade.space_lock.store.delete(index_key(space_id))

    def list_index(self) -> list[dict[str, Any]]:
        store = self._facade.space_lock.store
        entries = (store.read_json(key) for key in store.list_keys(INDEX_PREFIX))
        return [stored[0] for stored in entries if stored is not None]

    def _change_status(
        self, space_id: str, change: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> None:
        """Rewrite status.json, starting again from a fresh read when another writer got in between."""
        for _ in range(_MAX_STATUS_WRITE_ATTEMPTS):
            status, etag = self._facade._read_status_with_etag(space_id)
            if status is None:
                raise SpaceNotFoundError(space_id)
            try:
                self._facade._write_status(space_id, change(status), if_match=etag)
                return
            except ClientError as error:
                if not self._facade._is_precondition_failed(error):
                    raise
        raise ServiceError(
            f"Space '{space_id}' is busy: its status kept changing. Try again.", status_code=409
        )


class SchedulerTick:
    """Starts the refreshes that are due, once across all replicas; run on a timer by every replica."""

    name = "schedule"

    def __init__(
        self,
        service: "CodeKBService",
        *,
        clock: Callable[[], datetime],
        replica_id: str,
        interval_seconds: int,
        catch_up_seconds: int,
        slot_retention_days: int,
    ) -> None:
        self._service = service
        self._clock = clock
        self._replica_id = replica_id
        self.interval_seconds = interval_seconds
        self._catch_up = timedelta(seconds=catch_up_seconds)
        self._slot_retention = timedelta(days=slot_retention_days)

    def run_once(self) -> None:
        now = self._clock()
        for entry in self._service.schedules.list_index():
            try:
                self._tick_space(entry, now)
            except Exception:
                logger.error("schedule.tick_failed space=%s", entry.get("space_id"), exc_info=True)

    def _tick_space(self, entry: dict[str, Any], now: datetime) -> None:
        space_id = entry["space_id"]
        schedule = RefreshSchedule(
            entry["frequency"], entry["time_utc"], entry.get("weekday"), None, entry["updated_at"]
        )
        slots = schedule.due_slots(now - self._catch_up, now)
        if not slots:
            return
        slot = slots[-1].strftime(SLOT_TIME_FORMAT)
        store = self._service.space_lock.store
        slot_key = f"{_slot_prefix(space_id)}{slot}.json"
        claim = self._slot_body("claimed", None, now)
        etag = store.create_json(slot_key, claim)
        if etag is None:
            logger.debug("schedule.slot.lost_race space=%s slot=%s", space_id, slot)
            return
        logger.info("schedule.slot.claimed space=%s slot=%s", space_id, slot)
        status = self._service._read_status(space_id)
        if status is None:
            store.delete(slot_key)
            store.delete(index_key(space_id))
            return
        if "refresh_schedule" not in status:
            store.delete(slot_key)
            return
        state, reason = self._start_refresh(space_id, status, entry.get("set_by_sub"))
        if state == "skipped":
            logger.info("schedule.slot.skipped space=%s slot=%s reason=%s", space_id, slot, reason)
        store.replace_json(slot_key, self._slot_body(state, reason, now, claim), etag)
        self._delete_old_slots(space_id, now)

    def _start_refresh(
        self, space_id: str, status: dict[str, Any], set_by_sub: str | None
    ) -> tuple[str, str | None]:
        """Start the refresh as the scheduler; the state and reason to record in the slot."""
        service = self._service
        change = AuditedChange(
            service.audit,
            SCHEDULER_ACTOR,
            "space.refresh",
            "space",
            space_id,
            None,
            lambda kind, target: service.read_status(target),
        )
        try:
            change.start({"schedule_set_by": status["refresh_schedule"].get("set_by")})
        except AuditUnavailableError:
            return "skipped", "audit_unavailable"
        with activated(change):
            try:
                service.refresh_space(space_id, actor="scheduler", actor_sub=set_by_sub)
            except SpaceBusyError as error:
                change.finish("denied", {"reason": "space_busy", "operation": error.operation})
                return "skipped", "space_busy"
            except PipelineCapacityError as error:
                change.finish("failed", {"error": safe_text(str(error))})
                return "skipped", "capacity"
            except SpaceNotFoundError as error:
                change.finish("failed", {"error": safe_text(str(error))})
                return "skipped", "space_missing"
            except ServiceError as error:
                change.finish("failed", {"error": safe_text(str(error))})
                return "skipped", "not_ready" if "is not ready" in str(error) else "space_busy"
        return "started", None

    def _slot_body(
        self, state: str, reason: str | None, now: datetime, claimed: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "state": state,
            "reason": reason,
            "replica_id": self._replica_id,
            "claimed_at": claimed["claimed_at"] if claimed else now.isoformat(),
            "updated_at": self._clock().isoformat(),
        }

    def _delete_old_slots(self, space_id: str, now: datetime) -> None:
        store = self._service.space_lock.store
        oldest_kept = now - self._slot_retention
        for key in store.list_keys(_slot_prefix(space_id)):
            slot_name = key.removeprefix(_slot_prefix(space_id)).removesuffix(".json")
            slot = datetime.strptime(slot_name, SLOT_TIME_FORMAT).replace(tzinfo=timezone.utc)
            if slot < oldest_kept:
                store.delete(key)


def scheduler_tick_for(service: "CodeKBService") -> SchedulerTick:
    return SchedulerTick(
        service,
        clock=service.space_lock.now,
        replica_id=current_replica_id(),
        interval_seconds=get_positive_int("coordination.scheduler.tick_seconds"),
        catch_up_seconds=get_positive_int("coordination.scheduler.catch_up_seconds"),
        slot_retention_days=get_positive_int("coordination.scheduler.slot_retention_days"),
    )
