"""Checkpoint of a space run in the KB bucket, so another replica can resume it after a crash.

``spaces/{space_id}/{kind}-checkpoint.json`` names the phases a refresh or a first analysis has
completed. The outputs a later phase needs are objects under ``spaces/{space_id}/runs/{run_id}/``,
written before the checkpoint says their phase is done. A write failure is logged and never fails
the run: the run then ends where an unrecorded run always did.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from typing import Any, Literal

from ..core.token_usage import TokenUsage
from ..persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
REFRESH_KIND = "refresh"
ANALYSIS_KIND = "analysis"
_SOURCE_ROOT = Path(__file__).resolve().parents[1]


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _checkpoint_key(space_id: str, kind: str = REFRESH_KIND) -> str:
    return f"spaces/{space_id}/{kind}-checkpoint.json"


def _run_prefix(space_id: str, run_id: str) -> str:
    return f"spaces/{space_id}/runs/{run_id}/"


def _phase_key(space_id: str, run_id: str, phase: str) -> str:
    return f"{_run_prefix(space_id, run_id)}{phase}.json"


def _batch_prefix(space_id: str, run_id: str) -> str:
    return f"{_run_prefix(space_id, run_id)}summarize/"


@cache
def code_fingerprint() -> str:
    """Hash of the backend source and default configuration this process runs.

    The package version is a placeholder and no build version reaches the image, so only the
    content says whether two replicas run the same code.
    """
    return fingerprint_of(_SOURCE_ROOT)


def fingerprint_of(source_root: Path) -> str:
    """Hash of the sorted relative paths and bytes of the Python files and core/default.yaml."""
    digest = hashlib.sha256()
    files = sorted(
        [*source_root.rglob("*.py"), source_root / "core" / "default.yaml"],
        key=lambda path: path.relative_to(source_root).as_posix(),
    )
    for path in files:
        digest.update(path.relative_to(source_root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


@dataclass
class RefreshCheckpoint:
    run_id: str
    code_fingerprint: str
    prior_commit: str
    new_commit: str
    branch: str | None
    refresh_actor_sub: str | None
    prior_state: str
    prior_vector_count: int | None
    started_at: str
    updated_at: str
    completed_phases: list[str] = field(default_factory=list)
    # The space_refresh token record as it was before this run, which the run adds itself to.
    prior_usage: dict[str, Any] | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": REFRESH_KIND,
            "run_id": self.run_id,
            "code_fingerprint": self.code_fingerprint,
            "prior_commit": self.prior_commit,
            "new_commit": self.new_commit,
            "branch": self.branch,
            "refresh_actor_sub": self.refresh_actor_sub,
            "prior_state": self.prior_state,
            "prior_vector_count": self.prior_vector_count,
            "prior_usage": self.prior_usage,
            "completed_phases": list(self.completed_phases),
            "started_at": self.started_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_json(cls, body: dict[str, Any]) -> RefreshCheckpoint:
        return cls(
            run_id=body["run_id"],
            code_fingerprint=body["code_fingerprint"],
            prior_commit=body["prior_commit"],
            new_commit=body["new_commit"],
            branch=body["branch"],
            refresh_actor_sub=body["refresh_actor_sub"],
            prior_state=body["prior_state"],
            prior_vector_count=body["prior_vector_count"],
            prior_usage=body.get("prior_usage"),
            completed_phases=list(body["completed_phases"]),
            started_at=body["started_at"],
            updated_at=body["updated_at"],
        )


@dataclass
class AnalysisCheckpoint:
    """A first analysis: what it was asked to do and which phases it has completed."""

    run_id: str
    code_fingerprint: str
    source_kind: Literal["git", "upload"]
    branch_requested: str | None
    run_parameters: dict[str, Any]
    actor_sub: str | None
    completed_phases: list[str]
    acquire: dict[str, Any] | None
    started_at: str
    updated_at: str

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": ANALYSIS_KIND,
            "run_id": self.run_id,
            "code_fingerprint": self.code_fingerprint,
            "source_kind": self.source_kind,
            "branch_requested": self.branch_requested,
            "run_parameters": dict(self.run_parameters),
            "actor_sub": self.actor_sub,
            "completed_phases": list(self.completed_phases),
            "acquire": self.acquire,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_json(cls, body: dict[str, Any]) -> AnalysisCheckpoint:
        return cls(
            run_id=body["run_id"],
            code_fingerprint=body["code_fingerprint"],
            source_kind=body["source_kind"],
            branch_requested=body["branch_requested"],
            run_parameters=dict(body["run_parameters"]),
            actor_sub=body["actor_sub"],
            completed_phases=list(body["completed_phases"]),
            acquire=body["acquire"],
            started_at=body["started_at"],
            updated_at=body["updated_at"],
        )


@dataclass
class ResumeState:
    """What a resuming run restores: the checkpoint, each completed phase's outputs, the summaries."""

    checkpoint: RefreshCheckpoint
    outputs: dict[str, dict[str, Any]]
    summarized: dict[str, str]
    usage: TokenUsage
    next_batch_seq: int = 0


@dataclass
class AnalysisResumeState:
    """What a resuming first analysis restores: the checkpoint and the components already described."""

    checkpoint: AnalysisCheckpoint
    summarized_ids: set[str]
    usage: TokenUsage
    next_batch_seq: int


class CheckpointWriter:
    """Records the checkpoint, phase outputs and summarization batches of one run."""

    def __init__(
        self,
        store: ConditionalObjectStore,
        space_id: str,
        run_id: str,
        kind: str = REFRESH_KIND,
    ) -> None:
        self._store = store
        self._space_id = space_id
        self._run_id = run_id
        self._kind = kind
        self._checkpoint: RefreshCheckpoint | AnalysisCheckpoint | None = None
        self._outputs_complete = True

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def started(self) -> bool:
        return self._checkpoint is not None

    def start(self, checkpoint: RefreshCheckpoint | AnalysisCheckpoint) -> None:
        """Write the first checkpoint, replacing any left by an earlier run of the space."""
        if self._write_checkpoint(checkpoint):
            self._checkpoint = checkpoint

    def adopt(self, checkpoint: RefreshCheckpoint | AnalysisCheckpoint) -> None:
        """Continue a checkpoint read back by a resuming run; it is already stored."""
        self._checkpoint = checkpoint

    def store_outputs(self, phase: str, outputs: dict[str, Any]) -> bool:
        """Store what a running phase has produced so far; ``phase_completed`` replaces it.

        Once an output could not be stored no later phase is recorded: the checkpoint must never
        name a phase whose output a resume would need and not find.
        """
        if self._checkpoint is None or not self._outputs_complete:
            return False
        if not self._put(_phase_key(self._space_id, self._run_id, phase), outputs):
            self._outputs_complete = False
        return self._outputs_complete

    def phase_completed(
        self,
        phase: str,
        outputs: dict[str, Any] | None = None,
        changes: dict[str, Any] | None = None,
    ) -> None:
        """Store the phase's outputs, then add it to the completed phases.

        ``changes`` are checkpoint fields the phase fixes, written with the phase. A phase the
        checkpoint already names, one a resumed run runs again, is left as it was.
        """
        if (
            self._checkpoint is None
            or phase in self._checkpoint.completed_phases
            or not self._outputs_complete
        ):
            return
        if outputs is not None and not self.store_outputs(phase, outputs):
            return
        updated = replace(
            self._checkpoint,
            completed_phases=[*self._checkpoint.completed_phases, phase],
            updated_at=_utcnow_iso(),
            **(changes or {}),
        )
        if self._write_checkpoint(updated):
            self._checkpoint = updated
            logger.info(
                f"{self._kind}.checkpoint",
                extra={"space_id": self._space_id, "run_id": self._run_id, "phase": phase},
            )

    def batch_completed(self, seq: int, descriptions: dict[str, str], usage: TokenUsage) -> None:
        """Store the descriptions of one summarization batch and the usage spent up to it."""
        if self._checkpoint is None:
            return
        self._put(
            f"{_batch_prefix(self._space_id, self._run_id)}{seq:06d}.json",
            {"descriptions": descriptions, "token_usage": usage.to_dict()},
        )

    def component_batch_completed(
        self, seq: int, component_ids: list[str], usage_delta: TokenUsage
    ) -> None:
        """Store the ids of one summarization batch and the usage spent since the previous one."""
        if self._checkpoint is None:
            return
        self._put(
            f"{_batch_prefix(self._space_id, self._run_id)}{seq:06d}.json",
            {"component_ids": component_ids, "token_usage": usage_delta.to_dict()},
        )

    def discard(self) -> None:
        """Delete the checkpoint, then every output of the run."""
        if self._checkpoint is None:
            return
        try:
            self._store.delete(_checkpoint_key(self._space_id, self._kind))
            prefix = _run_prefix(self._space_id, self._run_id)
            while keys := self._store.list_keys(prefix):
                for key in keys:
                    self._store.delete(key)
        except ConditionalStoreError as error:
            logger.warning(
                f"{self._kind}.checkpoint.discard_failed",
                extra={"space_id": self._space_id, "run_id": self._run_id, "error": str(error)},
            )
            return
        self._checkpoint = None

    def _write_checkpoint(self, checkpoint: RefreshCheckpoint | AnalysisCheckpoint) -> bool:
        return self._put(_checkpoint_key(self._space_id, self._kind), checkpoint.to_json())

    def _put(self, key: str, body: dict[str, Any]) -> bool:
        try:
            self._store.put_json(key, body)
        except ConditionalStoreError as error:
            logger.warning(
                f"{self._kind}.checkpoint.write_failed",
                extra={"space_id": self._space_id, "key": key, "error": str(error)},
            )
            return False
        return True


class CheckpointLoader:
    """Reads the checkpoint of a space and the outputs its completed phases left."""

    def __init__(self, store: ConditionalObjectStore, space_id: str) -> None:
        self._store = store
        self._space_id = space_id

    def load(self) -> ResumeState | None:
        """The resume state, or None when the space has no refresh checkpoint.

        Raises ConditionalStoreError when the bucket cannot be read or a stored object is
        unreadable.
        """
        stored = self._store.read_json(_checkpoint_key(self._space_id))
        if stored is None or stored[0].get("kind", REFRESH_KIND) != REFRESH_KIND:
            return None
        try:
            checkpoint = RefreshCheckpoint.from_json(stored[0])
        except (KeyError, TypeError) as error:
            raise ConditionalStoreError(
                f"unreadable checkpoint of space '{self._space_id}': {error}"
            ) from error
        outputs = self._read_phase_outputs(checkpoint.run_id)
        summarized, usage, next_batch_seq = self._read_batches(checkpoint.run_id)
        return ResumeState(checkpoint, outputs, summarized, usage, next_batch_seq)

    def _read_phase_outputs(self, run_id: str) -> dict[str, dict[str, Any]]:
        """Every phase output stored for the run, those of a phase still running included."""
        prefix = _run_prefix(self._space_id, run_id)
        outputs: dict[str, dict[str, Any]] = {}
        for key in self._store.list_keys(prefix):
            name = key.removeprefix(prefix)
            stored = self._store.read_json(key) if "/" not in name else None
            if stored is not None:
                outputs[name.removesuffix(".json")] = stored[0]
        return outputs

    def _read_batches(self, run_id: str) -> tuple[dict[str, str], TokenUsage, int]:
        """The descriptions of every batch, the usage the last one had accumulated, the next seq."""
        summarized: dict[str, str] = {}
        usage = TokenUsage()
        next_batch_seq = 0
        prefix = _batch_prefix(self._space_id, run_id)
        last_key: str | None = None
        while keys := self._store.list_keys(prefix, start_after=last_key):
            for key in keys:
                batch = self._store.read_json(key)
                if batch is None:
                    continue
                summarized.update(batch[0]["descriptions"])
                usage = TokenUsage.from_dict(batch[0]["token_usage"])
                next_batch_seq = int(key.removeprefix(prefix).removesuffix(".json")) + 1
            last_key = keys[-1]
        return summarized, usage, next_batch_seq

    def load_analysis(self) -> AnalysisResumeState | None:
        """The resume state of a first analysis, or None when the space has no analysis checkpoint.

        Raises ConditionalStoreError when the bucket cannot be read or a stored object is
        unreadable.
        """
        stored = self._store.read_json(_checkpoint_key(self._space_id, ANALYSIS_KIND))
        if stored is None:
            return None
        try:
            checkpoint = AnalysisCheckpoint.from_json(stored[0])
        except (KeyError, TypeError) as error:
            raise ConditionalStoreError(
                f"unreadable checkpoint of space '{self._space_id}': {error}"
            ) from error
        summarized_ids: set[str] = set()
        usage = TokenUsage()
        next_batch_seq = 0
        prefix = _batch_prefix(self._space_id, checkpoint.run_id)
        last_key: str | None = None
        while keys := self._store.list_keys(prefix, start_after=last_key):
            for key in keys:
                record = self._store.read_json(key)
                if record is None:
                    continue
                summarized_ids.update(record[0]["component_ids"])
                usage.merge(TokenUsage.from_dict(record[0]["token_usage"]))
                next_batch_seq = max(
                    next_batch_seq, int(key.removeprefix(prefix).removesuffix(".json")) + 1
                )
            last_key = keys[-1]
        return AnalysisResumeState(checkpoint, summarized_ids, usage, next_batch_seq)
