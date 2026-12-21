"""Stateless service layer wrapping all CodeKB operations.

Used by:
- FastAPI REST routes (uvicorn on ECS Fargate behind CloudFront, or local uvicorn)
- MCP server tools (same container, served at /mcp, or local stdio)
- CLI commands
"""

from __future__ import annotations

import socket  # noqa: F401  pinned module name; tests reach socket through it
import subprocess  # noqa: F401  pinned module name; tests reach subprocess through it
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

from ..analysis.orchestrator import AnalysisOrchestrator, AnalysisContext
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from ..core.config import ConfigError, get_config, require_config
from ..core.language_directive import LanguageDirective
from ..core.logging_utils import get_logger
from ..gitcreds.providers import get_provider, get_visibility  # noqa: F401  re-exported
from ..gitcreds.resolver import resolve_repo_credential  # noqa: F401  re-exported
from .component_queries import ComponentQueries
from .errors import (
    HyperspaceNotFoundError,
    OverviewInProgressError,  # noqa: F401  re-exported
    ServiceError,
    SourceNotAvailableError,
    SpaceBusyError,  # noqa: F401  re-exported
    SpaceNotFoundError,
)
from . import job_start
from .git_access import (  # noqa: F401  re-exported
    _GIT_SUBPROCESS_ENV,
    _embedded_url_token,
    build_git_env,
    lookup_repo_visibility,
    resolve_git_auth,
)
from .git_url_policy import (  # noqa: F401  re-exported
    ALLOWED_GIT_URL_SCHEMES,
    _host_in_allowlist,
    agent_hopper_enabled,
    allowed_git_hosts,
    business_relevance_enabled,
    git_private_addresses_allowed,
    git_url_credentials_allowed,
    overview_generation_enabled,
    validate_git_host,
    validate_git_url,
    zip_upload_enabled,
)
from .outbound_address_policy import (  # noqa: F401  re-exported
    _blocked_address_category,
    _resolve_host_addresses,
)
from .hyperspace_overview import HyperspaceOverviews
from .hyperspaces import QUERYABLE_STATUSES, Hyperspaces  # noqa: F401  re-exported
from .pipeline_pool import pipeline_pool  # noqa: F401  re-exported
from .analysis_pipeline import AnalysisPipeline
from .source_acquisition import SourceAcquisition
from .space_catalog import SpaceCatalog, SpaceLanguageSettingsView
from . import space_status_store
from .space_overview import SpaceOverviews
from .space_runs import SpaceRuns
from .space_status_store import SpaceStatusStore
from .space_status_view import SpaceStatusView
from .upload_intake import UploadIntake, _is_git_dir_member, safe_extract_zip  # noqa: F401  re-exported
from .space_ids import (  # noqa: F401  re-exported
    _slugify_to_space_id,
    generate_space_id,
    generate_space_id_from_name,
    generate_unique_space_id,
)

# The local source cache — its root path, its scratch-directory conventions, and
# the startup sweep — lives in source_provider, which owns that cache end to end.
# These names are re-exported from this module because refresh_orchestrator and
# api/app already import them from here.
from .source_provider import (
    SOURCE_CACHE_ROOT,
    WORK_DIR_ANALYSIS,
    WORK_DIR_REFRESH,
    SourceCodeProvider,
    sweep_source_cache_scratch,
)

logger = get_logger(__name__)


class CodeKBService:
    """Service layer for CodeKB — a process-wide singleton.

    Use ``CodeKBService.instance()`` to obtain the one shared instance. Direct
    construction (``CodeKBService()``) is rejected, emulating a private constructor.
    """

    # A source zip is rejected when its decompressed size exceeds this multiple
    # of the compressed-upload cap -- an effective compression-ratio ceiling
    # (zip-bomb guard). Tied to the upload cap so the two cannot drift apart.
    _MAX_DECOMPRESSION_RATIO = 10

    # The one shared instance, created lazily by instance().
    _instance: "CodeKBService | None" = None
    _constructing: bool = False
    _instance_lock: "threading.Lock" = threading.Lock()

    def __new__(cls, *args: object, **kwargs: object) -> "CodeKBService":
        if not cls._constructing:
            raise RuntimeError(
                "CodeKBService is a singleton; call CodeKBService.instance() "
                "instead of constructing it directly."
            )
        return super().__new__(cls)

    @classmethod
    def instance(cls) -> "CodeKBService":
        """Return the shared singleton, building it on first call.

        Thread-safe via double-checked locking: the lock is taken only while the
        instance is still unbuilt, so once it exists every call is a lock-free
        attribute read. The ``_constructing`` flag is flipped inside the lock so
        the direct-construction guard in ``__new__`` is never briefly open to
        another thread.
        """
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._constructing = True
                    try:
                        cls._instance = cls()
                    finally:
                        cls._constructing = False
        return cls._instance

    def __init__(self, kb_manager: KnowledgeBaseManager | None = None) -> None:
        self.kb_manager = kb_manager or KnowledgeBaseManager()
        self.orchestrator = AnalysisOrchestrator(self.kb_manager)
        # LRU cache of space contexts, each tagged with its KB version.
        self._context_cache: OrderedDict[str, AnalysisContext] = OrderedDict()
        # Guards the cache bookkeeping only.
        self._context_cache_lock = threading.Lock()
        self._max_cached_spaces = int(get_config("service.max_cached_spaces"))
        if self._max_cached_spaces < 1:
            raise ConfigError(
                f"service.max_cached_spaces must be >= 1, got {self._max_cached_spaces}"
            )
        # Version-check TTL in seconds (config is hours; 0 disables).
        self._refresh_check_ttl_s = (
            float(require_config("source_cache.refresh_check_ttl_hours")) * 3600.0
        )
        # version_of lets the provider check if its on-disk tree is behind this ETag.
        self.source_provider = SourceCodeProvider(
            self.kb_manager, version_of=self._get_current_etag
        )
        self.hyperspace_overviews = HyperspaceOverviews(self, self.kb_manager, self.source_provider)
        self.hyperspaces = Hyperspaces(self, self.kb_manager, self.source_provider)
        self.component_queries = ComponentQueries(self, self.kb_manager, self.source_provider)
        self.status_view = SpaceStatusView(self, self.kb_manager, self.source_provider)
        self.upload_intake = UploadIntake(self, self.kb_manager)
        self.source_acquisition = SourceAcquisition(self, self.kb_manager)
        self.space_overviews = SpaceOverviews(self, self.kb_manager)
        self.analysis_pipeline = AnalysisPipeline(self)
        self.space_runs = SpaceRuns(self, self.kb_manager)
        self.catalog = SpaceCatalog(self)
        self.status_store = SpaceStatusStore(self)

    # ── helpers ──────────────────────────────────────────────────────────

    def _ensure_context_cached(self, space_id: str) -> None:
        """Load a space's context into memory if missing, so reading its source
        also keeps its KB + call graph resident.

        Best-effort — any error is swallowed so warming never fails the read (no KB
        yet, or an S3 hiccup). A real context load elsewhere still raises.
        """
        try:
            self._load_context(space_id)
        except SpaceNotFoundError:
            pass
        except Exception as e:
            logger.debug(f"Could not warm context for '{space_id}': {e}")

    def _load_context(self, space_id: str) -> AnalysisContext:
        """Load space context (KB + catalog + flow analyzer), cached per space."""
        # Drop the cached context if the KB changed in S3 (TTL-gated).
        self._reconcile_version(space_id)
        with self._context_cache_lock:
            cached = self._context_cache.get(space_id)
            if cached is not None:
                self._context_cache.move_to_end(space_id)  # now most recently used
                return cached

        # Loaded outside the lock on purpose: load_space reads S3 and can take
        # seconds. Holding the lock across it would make one slow space block cache
        # lookups for every other space.
        try:
            ctx = self.orchestrator.load_space(space_id)
        except FileNotFoundError:
            raise SpaceNotFoundError(space_id)
        if ctx is None:
            raise SpaceNotFoundError(space_id)

        # Tag with the version it was built from (the provider compares it to the
        # on-disk tree to decide re-hydration).
        ctx.etag = self._read_kb_etag(space_id)
        ctx.checked_at = time.monotonic()

        with self._context_cache_lock:
            # The lock was released during the load, so another thread may have
            # cached this same space meanwhile. Prefer the entry already there, so
            # callers share one object instead of accumulating duplicate copies.
            existing = self._context_cache.get(space_id)
            if existing is not None:
                self._context_cache.move_to_end(space_id)
                return existing
            self._context_cache[space_id] = ctx

            while len(self._context_cache) > self._max_cached_spaces:
                evicted_id, _ = self._context_cache.popitem(last=False)
                logger.debug(
                    f"Evicted coldest space context '{evicted_id}' "
                    f"(cache at limit {self._max_cached_spaces})"
                )
        return ctx

    def _reconcile_version(self, space_id: str) -> None:
        """Drop the cached context if knowledge_base.json changed in S3.

        One HEAD per space per TTL. Never raises.
        """
        if self._refresh_check_ttl_s <= 0:
            return
        now = time.monotonic()
        with self._context_cache_lock:
            ctx = self._context_cache.get(space_id)
            if ctx is None:
                return  # nothing cached → the load sets the baseline
            if (now - ctx.checked_at) < self._refresh_check_ttl_s:
                return  # within TTL
            recorded = ctx.etag

        latest = self._read_kb_etag(space_id)  # HEAD outside the lock
        with self._context_cache_lock:
            ctx = self._context_cache.get(space_id)
            if ctx is None or latest is None:
                return  # gone, or HEAD failed (rare) → retry next call
            if recorded is not None and recorded != latest:
                logger.info(f"Space '{space_id}' knowledge base changed; dropping context")
                # Pop inline, not invalidate_context: we already hold the (non-reentrant) lock.
                self._context_cache.pop(space_id, None)
            else:
                ctx.etag = latest
                ctx.checked_at = now

    def _read_kb_etag(self, space_id: str) -> str | None:
        """Current S3 ETag of a space's knowledge_base.json, via HEAD. None on a miss."""
        try:
            bucket = self.kb_manager._get_s3_bucket()
            key = self.kb_manager._get_s3_key(space_id)
            resp = self.kb_manager.s3_client.head_object(Bucket=bucket, Key=key)
            etag = resp.get("ETag")
            return etag if isinstance(etag, str) else None
        except Exception as e:
            logger.debug(f"Could not read knowledge base ETag for '{space_id}': {e}")
            return None

    def _get_current_etag(self, space_id: str) -> str | None:
        """The ETag of the cached context, for the provider's disk-staleness check."""
        with self._context_cache_lock:
            ctx = self._context_cache.get(space_id)
            return ctx.etag if ctx else None

    def invalidate_context(self, space_id: str) -> None:
        """Remove a space from the context cache."""
        with self._context_cache_lock:
            self._context_cache.pop(space_id, None)

    # ── source code management ──────────────────────────────────────────

    def _source_local_path(self, space_id: str) -> Path:
        """Local path of a space's cached source tree."""
        return self.source_provider.cache_path(space_id)

    def _analysis_work_path(self, space_id: str) -> Path:
        """Local path of the analysis pipeline's working tree for a space.

        Distinct from the cache path on purpose. A working tree is scratch owned by a
        running pipeline, so it must never be evicted; the ``-analysis`` suffix puts
        it outside the eviction namespace, mirroring the refresh pipeline's
        ``-refresh`` clone.
        """
        return self.source_provider.work_path(space_id, WORK_DIR_ANALYSIS)

    def _source_s3_key(self, space_id: str) -> str:
        """S3 key for the archived source tarball."""
        return self.source_provider.source_s3_key(space_id)

    def read_source(self, space_id: str, rel_path: str) -> str:
        """Read one file from a space's source.

        Front door: warms the context cache, then reads via the provider (hydrates
        from S3 on a miss, retries once if the tree is evicted mid-read).

        Args:
            space_id: Space to read from.
            rel_path: Path relative to the source root.

        Returns:
            File contents, with undecodable bytes replaced.

        Raises:
            ValueError: If rel_path escapes the source root.
            FileNotFoundError: If the file does not exist in the repository.
            SourceNotAvailableError: If the archive cannot be fetched from S3.
        """
        self._ensure_context_cached(space_id)
        return self.source_provider.read_text(space_id, rel_path)

    def list_source(self, space_id: str, rel_path: str = "") -> list[tuple[str, bool]]:
        """List the visible children of a directory in a space's source.

        Front door: warms the context cache, then lists via the provider. See
        ``read_source`` for details.

        Args:
            space_id: Space to list from.
            rel_path: Directory relative to the source root. Empty for the root.

        Returns:
            ``(path relative to the source root, is a directory)`` pairs, sorted by
            name.

        Raises:
            ValueError: If rel_path escapes the source root.
            NotADirectoryError: If the path is not a directory in the repository.
            SourceNotAvailableError: If the archive cannot be fetched from S3.
        """
        self._ensure_context_cached(space_id)
        return self.source_provider.list_dir(space_id, rel_path)

    def ensure_source_local(self, space_id: str) -> Path:
        """Ensure a space's source is local and return its root.

        Front door for callers that need the root path to walk themselves: warms
        the context cache, then hydrates from S3 on a miss.

        Prefer ``read_source`` / ``list_source`` for a single file or a listing —
        they retry once if the tree is evicted mid-read, which a bare path can't.

        Args:
            space_id: Space whose source is needed.

        Returns:
            Path to the extracted source root.

        Raises:
            SourceNotAvailableError: If the archive cannot be fetched from S3.
        """
        self._ensure_context_cached(space_id)
        return self.source_provider.source_root(space_id)

    def source_subdir(self, space_id: str, rel_path: str = "") -> Path:
        """Safe absolute path to a subdirectory of a space's source.

        Front door for callers that walk a subtree themselves: warms the context
        cache, hydrates on a miss, and rejects a rel_path that escapes the root.

        Args:
            space_id: Space whose source is needed.
            rel_path: Directory relative to the source root. Empty for the root.

        Returns:
            The resolved absolute path (which may or may not exist yet).

        Raises:
            ValueError: If rel_path escapes the source root.
            SourceNotAvailableError: If the archive cannot be fetched from S3.
        """
        root = self.ensure_source_local(space_id)
        return self.source_provider.resolve_within(root, rel_path)

    # ── space management ──────────────────────────────────────────────

    def list_spaces(self) -> list[dict[str, Any]]:
        return self.catalog.list_spaces()

    def get_space(self, space_id: str) -> dict[str, Any]:
        return self.catalog.get_space(space_id)

    async def delete_space(self, space_id: str) -> dict[str, Any]:
        return await self.catalog.delete_space(space_id)

    # ── S3 status helpers ───────────────────────────────────────────────

    def read_space_language_settings(self, space_id: str) -> SpaceLanguageSettingsView:
        return self.catalog.read_space_language_settings(space_id)

    def _resolve_overview_language(self, space_id: str) -> LanguageDirective:
        return self.catalog._resolve_overview_language(space_id)

    def _resolve_analysis_language(self, space_id: str) -> LanguageDirective:
        return self.catalog._resolve_analysis_language(space_id)

    def read_status(self, space_id: str) -> dict[str, Any] | None:
        return self.status_store.read_status(space_id)

    def write_status(self, space_id: str, status: dict[str, Any]) -> None:
        self.status_store.write_status(space_id, status)

    def _write_status(
        self, space_id: str, status: dict[str, Any], *, if_match: str | None = None
    ) -> None:
        self.status_store._write_status(space_id, status, if_match=if_match)

    def _read_status(self, space_id: str) -> dict[str, Any] | None:
        return self.status_store._read_status(space_id)

    def _read_status_with_etag(
        self, space_id: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        return self.status_store._read_status_with_etag(space_id)

    def mark_space_deleting(self, space_id: str) -> None:
        self.status_store.mark_space_deleting(space_id)

    def _update_pipeline_status(
        self,
        space_id: str,
        status: str,
        step: str,
        step_status: str,
        extra: dict[str, Any] | None = None,
        refresh_run: bool = False,
    ) -> None:
        self.status_store._update_pipeline_status(
            space_id, status, step, step_status, extra, refresh_run
        )

    _model_metadata = staticmethod(space_status_store._model_metadata)
    _creation_usage = staticmethod(space_status_store._creation_usage)
    _record_recurring_usage = staticmethod(space_status_store._record_recurring_usage)


    # ── source acquisition steps ───────────────────────────────────────

    def _fetch_remote_refs(
        self, git_url: str, env: dict[str, str] | None = None
    ) -> tuple[list[str], list[str]] | None:
        return self.source_acquisition._fetch_remote_refs(git_url, env)

    def list_remote_branches(self, git_url: str, actor_sub: str | None = None) -> dict[str, Any]:
        return self.source_acquisition.list_remote_branches(git_url, actor_sub)

    def _acquire_source_git(
        self,
        space_id: str,
        source_dir: Path,
        git_url: str,
        branch: str | None = None,
        actor_sub: str | None = None,
    ) -> dict[str, Any] | None:
        return self.source_acquisition._acquire_source_git(
            space_id, source_dir, git_url, branch, actor_sub
        )

    def _acquire_source_upload(
        self, space_id: str, source_dir: Path, space_name: str
    ) -> dict[str, Any] | None:
        return self.source_acquisition._acquire_source_upload(space_id, source_dir, space_name)

    # ── unified pipeline ────────────────────────────────────────────────

    def _run_pipeline(
        self,
        space_id: str,
        source_dir: Path,
        summarize: bool,
        omit_low_business_relevance: bool,
        acquire_source: Callable[[], dict[str, Any] | None],
    ) -> None:
        self.analysis_pipeline._run_pipeline(
            space_id, source_dir, summarize, omit_low_business_relevance, acquire_source
        )

    def _run_summarization(
        self,
        space_id: str,
        source_dir: Path,
        ctx: AnalysisContext,
        omit_low_business_relevance: bool = False,
    ) -> dict[str, Any] | None:
        return self.analysis_pipeline._run_summarization(
            space_id, source_dir, ctx, omit_low_business_relevance
        )

    def _run_space_overview(
        self,
        space_id: str,
    ) -> dict[str, Any] | None:
        return self.space_overviews._run_space_overview(space_id)

    def get_space_overview_document(self, space_id: str, doc_key: str) -> str:
        return self.space_overviews.get_space_overview_document(space_id, doc_key)

    _overview_run_is_fresh = staticmethod(SpaceOverviews._overview_run_is_fresh)

    # Recorded on the space or hyperspace when its job's thread could not start.
    _JOB_START_FAILED = job_start.JOB_START_FAILED
    _undo_unless_submitted = staticmethod(job_start.undo_unless_submitted)
    _is_precondition_failed = staticmethod(job_start.is_precondition_failed)

    def start_overview_generation(
        self, space_id: str, overview_language: str | None = None
    ) -> dict[str, Any]:
        return self.space_overviews.start_overview_generation(space_id, overview_language)

    def _finalize_pipeline(
        self,
        space_id: str,
        ctx: AnalysisContext,
        summarize: bool,
        summary_stats: dict[str, Any] | None,
        source_metadata: dict[str, Any],
    ) -> None:
        self.analysis_pipeline._finalize_pipeline(
            space_id, ctx, summarize, summary_stats, source_metadata
        )

    def start_analysis(
        self,
        git_url: str,
        branch: str | None = None,
        summarize: bool = False,
        omit_low_business_relevance: bool = False,
        space_name: str | None = None,
        created_by: str | None = None,
        actor_sub: str | None = None,
        visibility: str | None = None,
        overview_language: str | None = None,
        analysis_language: str | None = None,
    ) -> dict[str, Any]:
        return self.space_runs.start_analysis(
            git_url,
            branch,
            summarize,
            omit_low_business_relevance,
            space_name,
            created_by,
            actor_sub,
            visibility,
            overview_language,
            analysis_language,
        )

    # ── space refresh ──────────────────────────────────────────────────

    def refresh_space(
        self,
        space_id: str,
        actor: str | None = None,
        actor_sub: str | None = None,
    ) -> dict[str, Any]:
        return self.space_runs.refresh_space(space_id, actor, actor_sub)

    def _run_refresh_pipeline(
        self,
        space_id: str,
        prior_status: dict[str, Any],
        git_env: dict[str, str] | None = None,
    ) -> None:
        self.space_runs._run_refresh_pipeline(space_id, prior_status, git_env)

    def _fail_in_progress_refresh_steps(self, status: dict[str, Any], now_iso: str) -> None:
        self.space_runs._fail_in_progress_refresh_steps(status, now_iso)

    # ── zip upload ──────────────────────────────────────────────────────

    def _upload_s3_key(self, space_id: str) -> str:
        return self.upload_intake._upload_s3_key(space_id)

    def _max_upload_bytes(self) -> int:
        return self.upload_intake._max_upload_bytes()

    def _max_extract_bytes(self) -> int:
        return self.upload_intake._max_extract_bytes()

    def _generate_unique_space_id(
        self, raw: str, from_git_url: bool = False, max_attempts: int = 5
    ) -> str:
        """Generate a space ID that doesn't collide with an existing space.

        Retries with a fresh random suffix up to max_attempts times.
        """
        return generate_unique_space_id(
            raw,
            lambda space_id: self._read_status(space_id) is not None,
            from_git_url=from_git_url,
            max_attempts=max_attempts,
        )

    def generate_upload_url(
        self,
        space_name: str,
        summarize: bool = False,
        omit_low_business_relevance: bool = False,
        created_by: str | None = None,
        actor_sub: str | None = None,
    ) -> dict[str, Any]:
        return self.upload_intake.generate_upload_url(
            space_name, summarize, omit_low_business_relevance, created_by, actor_sub
        )

    def start_upload_analysis(
        self,
        space_id: str,
        space_name: str,
        summarize: bool = False,
        omit_low_business_relevance: bool = False,
        created_by: str | None = None,
        actor_sub: str | None = None,
        overview_language: str | None = None,
        analysis_language: str | None = None,
    ) -> dict[str, Any]:
        return self.upload_intake.start_upload_analysis(
            space_id,
            space_name,
            summarize,
            omit_low_business_relevance,
            created_by,
            actor_sub,
            overview_language,
            analysis_language,
        )

    def get_analysis_status(self, space_id: str) -> dict[str, Any]:
        return self.status_view.get_analysis_status(space_id)

    # ── global metrics ────────────────────────────────────────────────────

    def get_global_metrics(
        self, spaces: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        return self.status_view.get_global_metrics(spaces)

    # ── raw knowledge base ──────────────────────────────────────────────

    def get_knowledge_base_raw(self, space_id: str) -> dict[str, Any]:
        return self.component_queries.get_knowledge_base_raw(space_id)

    def _vector_keys_for_space(self, space_id: str) -> list[str]:
        return self.component_queries.vector_keys_for_space(space_id)

    # ── code querying ───────────────────────────────────────────────────

    def find_component(self, space_id: str, name: str) -> dict[str, Any] | None:
        return self.component_queries.find_component(space_id, name)

    def _read_component_source(self, space_id: str, ctx: AnalysisContext, comp) -> str | None:
        return self.component_queries.read_component_source(space_id, ctx, comp)

    def get_vector_description(self, space_id: str, component_id: str) -> str | None:
        return self.component_queries.get_vector_description(space_id, component_id)

    def get_vector_descriptions(
        self, space_id: str, component_ids: list[str]
    ) -> dict[str, str]:
        return self.component_queries.get_vector_descriptions(space_id, component_ids)

    def search_components(
        self, space_id: str, pattern: str, component_type: str | None = None
    ) -> list[dict[str, Any]]:
        return self.component_queries.search_components(space_id, pattern, component_type)

    def list_components(
        self, space_id: str, component_type: str | None = None
    ) -> list[dict[str, Any]]:
        return self.component_queries.list_components(space_id, component_type)

    def get_stats(self, space_id: str) -> dict[str, Any]:
        return self.component_queries.get_stats(space_id)

    # ── flow analysis ───────────────────────────────────────────────────

    def trace_flow(self, space_id: str, component: str, depth: int = 10) -> dict[str, Any] | None:
        return self.component_queries.trace_flow(space_id, component, depth)

    def show_dependencies(self, space_id: str, component: str) -> dict[str, Any] | None:
        return self.component_queries.show_dependencies(space_id, component)

    def get_call_graph_with_source(
        self, space_id: str, component_id: str, depth: int
    ) -> dict[str, Any] | None:
        return self.component_queries.get_call_graph_with_source(space_id, component_id, depth)

    def get_call_graph_with_source_diagnosed(
        self, space_id: str, component_id: str, depth: int
    ) -> tuple[dict[str, Any] | None, str | None]:
        return self.component_queries.get_call_graph_with_source_diagnosed(
            space_id, component_id, depth
        )

    # ── summarizer support ──────────────────────────────────────────────

    def get_max_depth(self, space_id: str) -> int:
        return self.component_queries.get_max_depth(space_id)

    def get_call_depths(self, space_id: str) -> dict[str, int]:
        return self.component_queries.get_call_depths(space_id)

    def get_components_by_depth(self, space_id: str, depth: int) -> list[str]:
        return self.component_queries.get_components_by_depth(space_id, depth)

    def get_business_relevance_tier(self, space_id: str, component_id: str) -> str | None:
        return self.component_queries.get_business_relevance_tier(space_id, component_id)

    # ── semantic search ─────────────────────────────────────────────────

    def semantic_search(
        self, query: str, n_results: int | None = None, space_id: str | None = None
    ) -> list[dict[str, Any]]:
        return self.component_queries.semantic_search(query, n_results, space_id)

    def global_semantic_search(
        self,
        query: str,
        n_results: int | None = None,
        space_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        return self.component_queries.global_semantic_search(query, n_results, space_ids)

    def index_component_description(
        self, space_id: str, component_key: str, description: str
    ) -> str:
        return self.component_queries.index_component_description(
            space_id, component_key, description
        )

    def _vector_file_path(self, space_id: str, file_path: Path) -> str:
        """The path creation stores. Refresh summarizes from its clone, which is deleted after."""
        clone_dir = self.source_provider.work_path(space_id, WORK_DIR_REFRESH)
        try:
            relative = Path(file_path).relative_to(clone_dir)
        except ValueError:
            return str(file_path)
        return str(self.source_provider.cache_path(space_id) / relative)

    # ── hyperspaces ─────────────────────────────────────────────────────

    def _hyperspace_s3_key(self, hyperspace_id: str) -> str:
        return self.hyperspaces.hyperspace_s3_key(hyperspace_id)

    def list_hyperspaces(
        self, *, status_sink: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        return self.hyperspaces.list_hyperspaces(status_sink=status_sink)

    def _read_hyperspace(self, hyperspace_id: str) -> dict[str, Any] | None:
        return self.hyperspaces.read_hyperspace(hyperspace_id)

    def _read_hyperspace_with_etag(
        self, hyperspace_id: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        return self.hyperspaces.read_hyperspace_with_etag(hyperspace_id)

    def create_hyperspace(
        self,
        name: str,
        space_ids: list[str],
        created_by: str | None = None,
        created_by_sub: str | None = None,
    ) -> dict[str, Any]:
        return self.hyperspaces.create_hyperspace(name, space_ids, created_by, created_by_sub)

    def read_hyperspace_config(self, hyperspace_id: str) -> dict[str, Any] | None:
        return self.hyperspaces.read_hyperspace_config(hyperspace_id)

    def get_hyperspace(
        self, hyperspace_id: str, *, status_sink: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return self.hyperspaces.get_hyperspace(hyperspace_id, status_sink=status_sink)

    def update_hyperspace(
        self,
        hyperspace_id: str,
        space_ids: list[str] | None = None,
        updated_by: str | None = None,
    ) -> dict[str, Any]:
        return self.hyperspaces.update_hyperspace(hyperspace_id, space_ids, updated_by)

    def delete_hyperspace(self, hyperspace_id: str) -> dict[str, Any]:
        return self.hyperspaces.delete_hyperspace(hyperspace_id)

    def _write_hyperspace(self, cfg: dict[str, Any], *, if_match: str | None = None) -> None:
        self.hyperspaces.write_hyperspace(cfg, if_match=if_match)

    # ── hyperspace overview (summary-of-summaries) ──────────────────────

    def get_hyperspace_overview_document(self, hyperspace_id: str, doc_key: str) -> str:
        return self.hyperspace_overviews.get_hyperspace_overview_document(hyperspace_id, doc_key)

    def start_hyperspace_overview_generation(self, hyperspace_id: str) -> dict[str, Any]:
        return self.hyperspace_overviews.start_hyperspace_overview_generation(hyperspace_id)

    def _run_hyperspace_overview(self, hyperspace_id: str) -> dict[str, Any] | None:
        return self.hyperspace_overviews.run_hyperspace_overview(hyperspace_id)


# ── exceptions ──────────────────────────────────────────────────────────
#
# Defined in service/errors.py and re-exported here. The definitions moved so
# source_provider can raise them without importing this module (import cycle);
# the re-export keeps `from ...service.codekb_service import ServiceError`
# working for the API routes that already import from here.

__all__ = [
    "SOURCE_CACHE_ROOT",
    "CodeKBService",
    "HyperspaceNotFoundError",
    "ServiceError",
    "SourceNotAvailableError",
    "SpaceNotFoundError",
    "sweep_source_cache_scratch",
    "zip_upload_enabled",
]
