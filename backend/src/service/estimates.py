"""Pre-analysis estimates: a short job on the pipeline pool that sizes the first summarization of a source.

POST starts the job and returns an estimate id; the result is read back under that id. The job
clones a repository or extracts a staged archive, counts what the first index would send to the
model, and stores the result in the KB bucket. It calls no model and no AWS service but S3.
"""

from __future__ import annotations

import logging
import math
import re
import shutil
import subprocess
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError

from ..analysis.errors import GitCommandError
from ..analysis.git_ops import clone_shallow, redact_git_url
from ..analysis.summarization_estimate import (
    EstimateReport,
    EstimateSettings,
    estimate_summarization,
)
from ..core.config import get_config, get_positive_int
from ..core.file_utils import discard_directory
from ..core.llm_settings import Workload
from ..core.llm_settings import resolve as resolve_llm_settings
from ..core.logging_utils import ConfigurationError
from ..persistence.conditional_store import ConditionalObjectStore
from .errors import ServiceError
from .git_access import build_git_env
from .git_url_policy import validate_git_url
from .job_start import undo_unless_submitted
from .pipeline_pool import pipeline_pool
from .source_provider import WORK_DIR_ANALYSIS
from .zip_extraction import extract_zip_flattening_single_root

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
UPLOAD_URL_EXPIRES_IN_SECONDS = 3600
INTERRUPTED_MESSAGE = "estimate interrupted"
_ESTIMATE_ID_PATTERN = re.compile(r"[0-9a-f]{32}")
_STATE_AWAITING_UPLOAD = "awaiting_upload"
_STATE_RUNNING = "running"
_STATE_SUCCEEDED = "succeeded"
_STATE_FAILED = "failed"
_CLONE_FAILED_MESSAGE = (
    "Git clone failed. Check the repository URL, branch, and access, then try again."
)
_NOT_COMPLETED_MESSAGE = "The estimate could not be completed."


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _configured_float(key: str, *, optional: bool = False) -> float | None:
    raw = get_config(key)
    if raw is None and optional:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ConfigurationError(f"{key} must be a number, got {raw!r}") from None
    if value <= 0:
        raise ConfigurationError(f"{key} must be greater than 0, got {value}")
    return value


@dataclass(frozen=True)
class EstimateConfig:
    """Everything an estimate reads from the configuration, read once when it is started."""

    settings: EstimateSettings
    prices_usd_per_million: tuple[float, float] | None
    seconds_per_request: float
    concurrency: int

    @classmethod
    def from_config(cls) -> EstimateConfig:
        # The summarizer module imports the service facade, which imports this module.
        from ..vector.summarization_budget import TOKENS_PER_WORD
        from ..vector.topdown_summarizer import INSTRUCTION_OVERHEAD_WORDS

        price_input = _configured_float("estimates.price_input_usd_per_million", optional=True)
        price_output = _configured_float("estimates.price_output_usd_per_million", optional=True)
        settings = EstimateSettings(
            tokens_per_description=get_positive_int("estimates.tokens_per_description"),
            descriptions_per_function=_configured_float("estimates.descriptions_per_function"),
            chars_per_token=_configured_float("estimates.chars_per_token", optional=True),
            tokens_per_word=TOKENS_PER_WORD,
            prompt_overhead_tokens=INSTRUCTION_OVERHEAD_WORDS * TOKENS_PER_WORD,
            batch_size=get_positive_int("summarization.batch_size"),
            batch_depth_threshold=int(get_config("summarization.batch_depth_threshold")),
        )
        return cls(
            settings=settings,
            prices_usd_per_million=(
                (price_input, price_output)
                if price_input is not None and price_output is not None
                else None
            ),
            seconds_per_request=_configured_float("estimates.seconds_per_request"),
            concurrency=max(1, int(get_config("summarization.concurrency"))),
        )

    def result_body(self, report: EstimateReport) -> dict[str, Any]:
        """The IFACE-7 body for ``report``."""
        cost = None
        if self.prices_usd_per_million is not None:
            price_input, price_output = self.prices_usd_per_million
            cost = round(
                report.input_tokens * price_input / 1e6 + report.output_tokens * price_output / 1e6,
                6,
            )
        return {
            "files": report.files_analyzed,
            "estimated_input_tokens": report.input_tokens,
            "estimated_output_tokens": report.output_tokens,
            "estimated_cost": cost,
            "currency": None if cost is None else "USD",
            "estimated_seconds": math.ceil(
                report.requests * self.seconds_per_request / self.concurrency
            ),
            "assumptions": self._assumptions(report),
            "model_id": resolve_llm_settings(Workload.SUMMARIZATION).model_id,
        }

    def _assumptions(self, report: EstimateReport) -> list[str]:
        settings = self.settings
        if settings.chars_per_token is None:
            input_basis = f"{settings.tokens_per_word} tokens per word of function source"
        else:
            input_basis = f"{settings.chars_per_token:g} characters per token of function source"
        if self.prices_usd_per_million is None:
            price_line = "Cost is not estimated: prices not configured."
        else:
            price_input, price_output = self.prices_usd_per_million
            price_line = (
                f"Cost uses {price_input:g} USD per million input tokens and "
                f"{price_output:g} USD per million output tokens."
            )
        documents_line = (
            f"Includes {report.documents} document sections and API operations, described "
            "with one request and one description each."
        )
        return [
            *([documents_line] if report.documents else []),
            f"Each description is estimated at {settings.tokens_per_description} output tokens, "
            f"{settings.descriptions_per_function:g} per function.",
            f"Input tokens are estimated at {input_basis}, plus a fixed instruction block "
            f"of {settings.prompt_overhead_tokens} tokens per request.",
            price_line,
            f"The summarization needs {report.requests} requests of about "
            f"{self.seconds_per_request:g} seconds each, {self.concurrency} at a time.",
            "Business context, overview generation and retries are not included.",
        ]


class EstimateService:
    """Starts, reads, cancels and hands over pre-analysis estimates of a Git repository or an archive."""

    def __init__(
        self,
        store: ConditionalObjectStore,
        facade: "CodeKBService",
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._store = store
        self._facade = facade
        self._clock = clock

    @classmethod
    def from_facade(
        cls, facade: "CodeKBService", *, clock: Callable[[], datetime] = _utc_now
    ) -> EstimateService:
        store = ConditionalObjectStore(
            facade.kb_manager.s3_client, facade.kb_manager._get_s3_bucket()
        )
        return cls(store, facade, clock=clock)

    @staticmethod
    def _record_key(estimate_id: str) -> str:
        return f"estimates/{estimate_id}.json"

    @staticmethod
    def _archive_key(estimate_id: str) -> str:
        return f"estimates/{estimate_id}/source.zip"

    def upload_url(self, owner_sub: str) -> dict[str, Any]:
        """A presigned PUT URL for the archive to estimate; the estimate starts with ``start_upload``."""
        estimate_id = uuid4().hex
        self._store.create_json(
            self._record_key(estimate_id),
            self._new_record(estimate_id, owner_sub, {"type": "upload"}, _STATE_AWAITING_UPLOAD),
        )
        kb_manager = self._facade.kb_manager
        url = kb_manager.s3_client.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": kb_manager._get_s3_bucket(),
                "Key": self._archive_key(estimate_id),
                "ContentType": "application/zip",
            },
            ExpiresIn=UPLOAD_URL_EXPIRES_IN_SECONDS,
        )
        return {
            "estimate_id": estimate_id,
            "upload_url": url,
            "expires_in": UPLOAD_URL_EXPIRES_IN_SECONDS,
        }

    def start_git(
        self, git_url: str, branch: str | None, owner_sub: str, actor_sub: str | None
    ) -> dict[str, str]:
        """Start the estimate of a repository. Raises ServiceError for a refused URL and
        PipelineCapacityError, before anything is stored, when the pool is full."""
        git_url = validate_git_url(git_url)
        config = EstimateConfig.from_config()
        estimate_id = uuid4().hex
        source = {"type": "git", "git_url": redact_git_url(git_url), "branch": branch}
        with pipeline_pool().reserve("estimate", estimate_id) as slot:
            record_key = self._record_key(estimate_id)
            self._store.create_json(
                record_key, self._new_record(estimate_id, owner_sub, source, _STATE_RUNNING)
            )
            with undo_unless_submitted(slot, lambda: self._store.delete(record_key)):
                slot.submit(self._run_git, estimate_id, git_url, branch, actor_sub, config)
        logger.info("estimate started: id=%s source=git", estimate_id)
        return {"estimate_id": estimate_id, "state": _STATE_RUNNING}

    def start_upload(self, estimate_id: str, owner_sub: str) -> dict[str, str]:
        """Start the estimate of the archive sent to the URL of ``upload_url``."""
        found = self._read_owned(estimate_id, owner_sub)
        if found is None or self._is_expired(found[0]):
            raise ServiceError("Estimate not found.", status_code=404)
        record, etag = found
        if record["state"] != _STATE_AWAITING_UPLOAD:
            raise ServiceError("This estimate has already been started.", status_code=409)
        self._require_archive_within_limit(estimate_id)
        config = EstimateConfig.from_config()
        record_key = self._record_key(estimate_id)
        with pipeline_pool().reserve("estimate", estimate_id) as slot:
            if (
                self._store.replace_json(record_key, {**record, "state": _STATE_RUNNING}, etag)
                is None
            ):
                raise ServiceError("This estimate has already been started.", status_code=409)
            with undo_unless_submitted(slot, lambda: self._store.put_json(record_key, record)):
                slot.submit(self._run_upload, estimate_id, config)
        logger.info("estimate started: id=%s source=upload", estimate_id)
        return {"estimate_id": estimate_id, "state": _STATE_RUNNING}

    def get(self, estimate_id: str, owner_sub: str) -> dict[str, Any] | None:
        """The state and result of the caller's estimate; None when absent, expired or not the caller's."""
        found = self._read_owned(estimate_id, owner_sub)
        if found is None:
            return None
        record = found[0]
        if self._is_expired(record):
            if record["state"] != _STATE_RUNNING:
                return None
            record = {**record, "state": _STATE_FAILED, "error": INTERRUPTED_MESSAGE}
        return {
            "estimate_id": estimate_id,
            "state": record["state"],
            "result": record["result"],
            "error": record["error"],
        }

    def cancel(self, estimate_id: str, owner_sub: str) -> None:
        """Delete the caller's estimate and its staged archive; a missing or foreign one is left alone."""
        if self._read_owned(estimate_id, owner_sub) is None:
            return
        self._store.delete(self._record_key(estimate_id))
        self._store.delete(self._archive_key(estimate_id))

    def consume(self, estimate_id: str | None, owner_sub: str | None) -> dict[str, Any] | None:
        """The entry a new space records as its ``estimate``; the record and its archive are deleted.

        None, with a log line, when there is no finished estimate of this caller to use.
        """
        record = self._usable_record(estimate_id, owner_sub)
        if record is None:
            return None
        self._store.delete(self._record_key(record["estimate_id"]))
        self._store.delete(self._archive_key(record["estimate_id"]))
        return {
            "estimate_id": record["estimate_id"],
            "created_at": record["created_at"],
            "result": record["result"],
        }

    def stage_upload(self, estimate_id: str | None, owner_sub: str | None, upload_key: str) -> None:
        """Copy the archive of a finished upload estimate to ``upload_key``, in place of a second upload."""
        record = self._usable_record(estimate_id, owner_sub)
        if record is None or record["source"]["type"] != "upload":
            return
        bucket = self._facade.kb_manager._get_s3_bucket()
        try:
            self._facade.kb_manager.s3_client.copy_object(
                Bucket=bucket,
                Key=upload_key,
                CopySource={"Bucket": bucket, "Key": self._archive_key(record["estimate_id"])},
            )
        except (ClientError, BotoCoreError) as error:
            logger.warning(
                "estimate archive not copied: id=%s error=%s", estimate_id, type(error).__name__
            )

    def _usable_record(
        self, estimate_id: str | None, owner_sub: str | None
    ) -> dict[str, Any] | None:
        if not estimate_id or not owner_sub:
            return None
        found = self._read_owned(estimate_id, owner_sub)
        if found is None or self._is_expired(found[0]) or found[0]["state"] != _STATE_SUCCEEDED:
            logger.info("estimate not used: id=%s", estimate_id)
            return None
        return found[0]

    def _new_record(
        self, estimate_id: str, owner_sub: str, source: dict[str, Any], state: str
    ) -> dict[str, Any]:
        created_at = self._clock()
        ttl = timedelta(hours=get_positive_int("estimates.ttl_hours"))
        return {
            "schema_version": SCHEMA_VERSION,
            "estimate_id": estimate_id,
            "state": state,
            "owner_sub": owner_sub,
            "created_at": created_at.isoformat(),
            "expires_at": (created_at + ttl).isoformat(),
            "source": source,
            "result": None,
            "error": None,
        }

    def _read_owned(self, estimate_id: str, owner_sub: str) -> tuple[dict[str, Any], str] | None:
        if not _ESTIMATE_ID_PATTERN.fullmatch(estimate_id):
            return None
        found = self._store.read_json(self._record_key(estimate_id))
        if found is None or found[0]["owner_sub"] != owner_sub:
            return None
        return found

    def _is_expired(self, record: dict[str, Any]) -> bool:
        return self._clock() >= datetime.fromisoformat(record["expires_at"])

    def _require_archive_within_limit(self, estimate_id: str) -> None:
        s3_client = self._facade.kb_manager.s3_client
        bucket = self._facade.kb_manager._get_s3_bucket()
        key = self._archive_key(estimate_id)
        try:
            size = s3_client.head_object(Bucket=bucket, Key=key)["ContentLength"]
        except (ClientError, BotoCoreError):
            raise ServiceError(
                "Upload not found for this estimate. Upload the zip first."
            ) from None
        limit = self._facade._max_upload_bytes()
        if limit > 0 and size > limit:
            self._store.delete(key)
            raise ServiceError(
                f"Upload is too large ({size / (1024 * 1024):.1f} MB). "
                f"Maximum allowed is {limit // (1024 * 1024)} MB."
            )

    def _run_git(
        self,
        estimate_id: str,
        git_url: str,
        branch: str | None,
        actor_sub: str | None,
        config: EstimateConfig,
    ) -> None:
        def clone_into(source_dir: Path) -> None:
            try:
                clone_shallow(git_url, branch, source_dir, env=build_git_env(git_url, actor_sub))
            except (GitCommandError, subprocess.TimeoutExpired):
                raise ServiceError(_CLONE_FAILED_MESSAGE) from None

        self._run(estimate_id, clone_into, config)

    def _run_upload(self, estimate_id: str, config: EstimateConfig) -> None:
        self._run(
            estimate_id, lambda source_dir: self._extract_archive(estimate_id, source_dir), config
        )

    def _extract_archive(self, estimate_id: str, source_dir: Path) -> None:
        zip_path = source_dir.parent / f"estimate-{estimate_id}-upload.zip"
        try:
            body = self._facade.kb_manager.s3_client.get_object(
                Bucket=self._facade.kb_manager._get_s3_bucket(), Key=self._archive_key(estimate_id)
            )["Body"]
            with zip_path.open("wb") as staged:
                shutil.copyfileobj(body, staged)
            extract_zip_flattening_single_root(
                zip_path, source_dir, self._facade._max_extract_bytes()
            )
        except (zipfile.BadZipFile, ValueError) as error:
            raise ServiceError(f"Invalid zip file: {error}") from None
        finally:
            zip_path.unlink(missing_ok=True)

    def _run(
        self, estimate_id: str, acquire: Callable[[Path], None], config: EstimateConfig
    ) -> None:
        """The job body: acquire the source, estimate it, store the outcome, drop the working tree."""
        started = time.monotonic()
        source_dir = self._facade.source_provider.work_path(
            f"estimate-{estimate_id}", WORK_DIR_ANALYSIS
        )
        try:
            acquire(source_dir)
            report = estimate_summarization(source_dir, config.settings)
            outcome = {"state": _STATE_SUCCEEDED, "result": config.result_body(report)}
            files = report.files_analyzed
        except ServiceError as error:
            outcome, files = {"state": _STATE_FAILED, "error": str(error)}, 0
        except Exception as error:
            logger.warning("estimate failed: id=%s error=%s", estimate_id, type(error).__name__)
            outcome, files = {"state": _STATE_FAILED, "error": _NOT_COMPLETED_MESSAGE}, 0
        finally:
            discard_directory(source_dir)
        if outcome["state"] == _STATE_FAILED:
            self._store.delete(self._archive_key(estimate_id))
        self._store_outcome(estimate_id, outcome)
        logger.info(
            "estimate finished: id=%s files=%d seconds=%.1f",
            estimate_id,
            files,
            time.monotonic() - started,
        )

    def _store_outcome(self, estimate_id: str, outcome: dict[str, Any]) -> None:
        """Record the outcome unless the estimate was cancelled while it ran."""
        record_key = self._record_key(estimate_id)
        found = self._store.read_json(record_key)
        if found is None:
            return
        record, etag = found
        self._store.replace_json(record_key, {**record, **outcome}, etag)


@cache
def estimates_of(facade: "CodeKBService") -> EstimateService:
    """The one estimate service of a service instance."""
    return EstimateService.from_facade(facade)
