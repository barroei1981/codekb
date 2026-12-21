"""Hyperspace Overview: reading its documents, starting a run, and the background runner."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError

from ..core.logging_utils import get_logger
from ..core.token_usage import operation_usage
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from . import job_start
from .errors import HyperspaceNotFoundError, OverviewInProgressError
from .pipeline_pool import pipeline_pool
from .source_provider import SourceCodeProvider

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)


class HyperspaceOverviews:
    """Reads, starts and runs the Hyperspace Overview, a synthesis of its members' Space Overviews."""

    def __init__(
        self,
        facade: "CodeKBService",
        kb_manager: KnowledgeBaseManager,
        source_provider: SourceCodeProvider,
    ) -> None:
        self._facade = facade
        self.kb_manager = kb_manager
        self.source_provider = source_provider

    def _load_member_overview(self, space_id: str) -> dict[str, Any]:
        """Load one member space's metadata + its Space Overview documents.

        Reads the member's status.json for metadata and its persisted
        ``space_overview_docs`` catalog, then fetches the subset of overview
        markdown used for hyperspace synthesis. ``docs`` is empty when the
        member has no Space Overview yet — the generator reports that as a gap.
        """
        from ..vector.hyperspace_overview_generator import MEMBER_DOC_KEYS_FOR_SYNTHESIS

        status = self._facade._read_status(space_id) or {}
        docs: dict[str, str] = {}
        wanted = set(MEMBER_DOC_KEYS_FOR_SYNTHESIS)
        bucket = self.kb_manager._get_s3_bucket()
        for entry in status.get("space_overview_docs") or []:
            key = entry.get("key")
            s3_path = entry.get("s3_path")
            if key not in wanted or not s3_path:
                continue
            try:
                resp = self.kb_manager.s3_client.get_object(Bucket=bucket, Key=s3_path)
                docs[key] = resp["Body"].read().decode("utf-8")
            except Exception:
                logger.debug(f"Failed to read member overview doc {s3_path}", exc_info=True)

        bc = status.get("business_context")
        business_context = bc if isinstance(bc, str) else None

        return {
            "space_id": space_id,
            "space_name": status.get("space_name"),
            "component_count": status.get("component_count"),
            "languages": status.get("languages"),
            "business_context": business_context,
            "docs": docs,
        }

    def _member_overview_needs_generation(self, status: dict[str, Any] | None) -> bool:
        """Whether a member space's Space Overview must be (re)generated.

        Returns True when the space is READY and either has no Space Overview
        yet, or has one that a later code refresh marked stale (i.e. the overview
        is older than the latest indexed code). Non-READY spaces return False —
        their source/KB isn't in a state we can generate from, so we skip them
        and let the synthesis note the gap.
        """
        if not status or status.get("status") != "READY":
            return False
        docs = status.get("space_overview_docs") or []
        if not docs:
            return True
        return any(d.get("stale") for d in docs)

    def get_hyperspace_overview_document(self, hyperspace_id: str, doc_key: str) -> str:
        """Read a Hyperspace Overview markdown document from S3.

        Raises HyperspaceNotFoundError if the hyperspace, the doc_key, or the
        generated document does not exist.
        """
        cfg = self._facade._read_hyperspace(hyperspace_id)
        if not cfg:
            raise HyperspaceNotFoundError(hyperspace_id)

        from ..vector.hyperspace_overview_generator import HYPERSPACE_OVERVIEW_DOCUMENTS

        doc_def = next((d for d in HYPERSPACE_OVERVIEW_DOCUMENTS if d["key"] == doc_key), None)
        if not doc_def:
            raise HyperspaceNotFoundError(f"Unknown hyperspace overview document: {doc_key}")

        bucket = self.kb_manager._get_s3_bucket()
        s3_key = f"hyperspaces/{hyperspace_id}/docs/{doc_def['filename']}"
        try:
            resp = self.kb_manager.s3_client.get_object(Bucket=bucket, Key=s3_key)
            return resp["Body"].read().decode("utf-8")
        except Exception:
            raise HyperspaceNotFoundError(
                f"Overview document not found: {doc_key} for hyperspace {hyperspace_id}"
            )

    def start_hyperspace_overview_generation(self, hyperspace_id: str) -> dict[str, Any]:
        """Trigger Hyperspace Overview generation for an existing hyperspace.

        Synthesizes a system-level overview from the member spaces' existing
        Space Overview documents. Runs in a background thread and returns
        immediately.

        NOTE: this mirrors the Space Overview execution model (a slot on the
        in-process pipeline pool; raises PipelineCapacityError when the pool is
        full). For large hyperspaces this is a heavy, long-running
        Bedrock job; moving overview generation onto a shared job queue is
        tracked separately as an infrastructure change.
        """
        cfg, etag = self._facade._read_hyperspace_with_etag(hyperspace_id)
        if not cfg:
            raise HyperspaceNotFoundError(hyperspace_id)
        # Refuse a duplicate while a fresh run is in progress (double-click, retry
        # after a slow response, or a second user) — otherwise a second generator
        # starts, doubling Bedrock cost and making the final catalog depend on
        # whichever run finishes last.
        if self._facade._overview_run_is_fresh(cfg):
            raise OverviewInProgressError(hyperspace_id)

        # Reserve a pipeline slot before the claim write, so a 429 leaves no
        # in_progress claim behind. A lost claim below returns the slot.
        with pipeline_pool().reserve("hyperspace_overview", hyperspace_id) as slot:
            # Claim the run atomically BEFORE touching S3 objects: clear the catalog
            # and mark in_progress with a conditional write (IfMatch on the ETag we
            # just read). If another request claimed it between our read and write,
            # the write fails and we refuse rather than starting a second generator.
            prior_docs = cfg.get("hyperspace_overview_docs") or []
            cfg["hyperspace_overview_docs"] = []
            cfg["overview_status"] = "in_progress"
            cfg["overview_done"] = 0
            cfg["overview_total"] = 0
            cfg["overview_percent"] = 0.0
            cfg.pop("overview_error", None)
            cfg["updated_at"] = datetime.now(timezone.utc).isoformat()
            try:
                self._facade._write_hyperspace(cfg, if_match=etag)
            except ClientError as e:
                if job_start.is_precondition_failed(e):
                    raise OverviewInProgressError(hyperspace_id) from e
                raise

            # The claim is ours. If the job then fails to start, end the run failed
            # rather than leave it in_progress. The catalog is already empty and some
            # prior documents may be deleted, so it ends as a failed run would.
            def _undo_claim() -> None:
                cfg.update(
                    {
                        "overview_status": "failed",
                        "overview_error": job_start.JOB_START_FAILED,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }
                )
                self._facade._write_hyperspace(cfg)

            with job_start.undo_unless_submitted(slot, _undo_claim):
                # Now safe to delete the previously generated documents (the catalog
                # pointing at them was just cleared). A losing request never reaches
                # here, so it cannot delete the winner's documents.
                if prior_docs:
                    bucket = self.kb_manager._get_s3_bucket()
                    for doc in prior_docs:
                        s3_path = doc.get("s3_path")
                        if not s3_path:
                            continue
                        try:
                            self.kb_manager.s3_client.delete_object(Bucket=bucket, Key=s3_path)
                        except Exception:
                            logger.debug(
                                f"Failed to delete prior hyperspace overview doc {s3_path}",
                                exc_info=True,
                            )

                slot.submit(self._facade._run_hyperspace_overview, hyperspace_id)

        return {
            "hyperspace_id": hyperspace_id,
            "status": "SUBMITTED",
            "message": (
                "Hyperspace Overview generation started. "
                "Poll GET /api/hyperspaces/{id} for progress."
            ),
        }

    def run_hyperspace_overview(self, hyperspace_id: str) -> dict[str, Any] | None:
        """Background runner: synthesize and persist the hyperspace overview."""
        logger.info(f"[worker] Starting Hyperspace Overview generation for '{hyperspace_id}'...")
        try:
            from ..vector.hyperspace_overview_generator import (
                HYPERSPACE_OVERVIEW_DOCUMENTS,
                HyperspaceOverviewGenerator,
            )

            cfg = self._facade._read_hyperspace(hyperspace_id)
            if not cfg:
                logger.warning(
                    f"[worker] Hyperspace '{hyperspace_id}' disappeared before overview run"
                )
                return None

            space_ids = list(cfg.get("space_ids", []) or [])

            # Phase 1 — ensure every READY member has an up-to-date Space
            # Overview, (re)generating any that are missing or stale (older than
            # the latest code refresh). Synchronous and potentially slow/costly;
            # the UI warns and confirms before this is triggered. Overall
            # progress spans both this phase and the synthesis phase below.
            member_statuses = {sid: (self._facade._read_status(sid) or {}) for sid in space_ids}
            to_generate = [
                sid
                for sid in space_ids
                if self._member_overview_needs_generation(member_statuses[sid])
            ]
            synth_total = len(HYPERSPACE_OVERVIEW_DOCUMENTS)
            overall_total = len(to_generate) + synth_total

            def _write_progress(done: int) -> None:
                pct = round((done / overall_total) * 100, 1) if overall_total > 0 else 0.0
                cur = self._facade._read_hyperspace(hyperspace_id)
                if not cur:
                    return
                cur.update(
                    {
                        "overview_status": "in_progress",
                        "overview_total": overall_total,
                        "overview_done": done,
                        "overview_percent": pct,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }
                )
                self._facade._write_hyperspace(cur)

            _write_progress(0)
            for idx, sid in enumerate(to_generate):
                logger.info(
                    f"[worker] Hyperspace '{hyperspace_id}': ensuring member Space "
                    f"Overview {idx + 1}/{len(to_generate)} for '{sid}'"
                )
                # Synchronous; writes the member space's own docs + status.
                # Never raises (records the member's own failure and returns None).
                self._facade._run_space_overview(sid)
                _write_progress(idx + 1)

            # Phase 2 — synthesize the hyperspace overview from the (now
            # populated) member Space Overviews.
            members = [self._load_member_overview(sid) for sid in space_ids]
            gen_count = len(to_generate)
            generator = HyperspaceOverviewGenerator(
                hyperspace_id=hyperspace_id,
                hyperspace_name=cfg.get("name") or hyperspace_id,
                members=members,
                on_progress=lambda done, total: _write_progress(gen_count + done),
            )
            result = generator.generate_all()

            # Persist each generated .md file to S3.
            bucket = self.kb_manager._get_s3_bucket()
            doc_catalog = []
            for doc in result["documents"]:
                s3_path = f"hyperspaces/{hyperspace_id}/docs/{doc['filename']}"
                self.kb_manager.s3_client.put_object(
                    Bucket=bucket,
                    Key=s3_path,
                    Body=doc["content"].encode("utf-8"),
                    ContentType="text/markdown",
                )
                doc_catalog.append(
                    {
                        "key": doc["key"],
                        "title": doc["title"],
                        "s3_path": s3_path,
                        "generated_at": doc["generated_at"],
                    }
                )
                logger.info(f"[worker] Saved hyperspace overview doc: s3://{bucket}/{s3_path}")

            cur = self._facade._read_hyperspace(hyperspace_id) or cfg
            overview_usage = operation_usage([result["stats"]])
            token_usage = cur.get("token_usage") or {}
            prior_overview = token_usage.get("hyperspace_overview") or {}
            trigger = "manual" if prior_overview.get("generation_count") else "initial"
            if overview_usage:
                token_usage["hyperspace_overview"] = self._facade._record_recurring_usage(
                    prior_overview,
                    overview_usage,
                    trigger=trigger,
                    extra={"documents": result["stats"].get("generated", 0)},
                )
            # Provenance snapshot: the source identity each member overview was
            # synthesized from, so staleness can be computed per member on read.
            # Git members record their indexed commit; zip members have none
            # (immutable source — they change only via a membership swap, which
            # the space_id set diff catches).
            member_snapshot = []
            for sid in space_ids:
                st = self._facade._read_status(sid) or {}
                docs = st.get("space_overview_docs") or []
                ov_at = max(
                    (d.get("generated_at") for d in docs if d.get("generated_at")),
                    default=None,
                )
                member_snapshot.append(
                    {
                        "space_id": sid,
                        "space_name": st.get("space_name"),
                        "git_commit_hash": st.get("git_commit_hash"),
                        "overview_generated_at": ov_at,
                    }
                )

            cur.update(
                {
                    "overview_status": "completed",
                    "hyperspace_overview_docs": doc_catalog,
                    "overview_stats": result["stats"],
                    "overview_member_snapshot": member_snapshot,
                    "bedrock_model": self._facade._model_metadata(result["stats"].get("region")),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            if token_usage:
                cur["token_usage"] = token_usage
            self._facade._write_hyperspace(cur)

            logger.info(
                f"[worker] Hyperspace Overview complete: "
                f"{result['stats']['generated']} generated, "
                f"{result['stats']['failed']} failed"
            )
            return result["stats"]

        except Exception as e:
            cur = self._facade._read_hyperspace(hyperspace_id)
            if cur:
                cur.update(
                    {
                        "overview_status": "failed",
                        "overview_error": str(e),
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }
                )
                self._facade._write_hyperspace(cur)
            logger.error(
                f"[worker] Hyperspace Overview failed for {hyperspace_id}: {e}",
                exc_info=True,
            )
            return None
