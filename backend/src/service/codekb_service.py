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
from collections import OrderedDict
from functools import cached_property
from pathlib import Path
from typing import Any, Callable

from ..analysis.orchestrator import AnalysisOrchestrator, AnalysisContext
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from ..core.config import ConfigError, get_config, require_config
from ..core.language_directive import LanguageDirective
from ..gitcreds.providers import get_visibility  # noqa: F401  re-exported
from ..gitcreds.resolver import resolve_repo_credential  # noqa: F401  re-exported
from . import audit_log, chat_sessions, job_start, refresh_schedules, space_status_store
from .analysis_pipeline import AnalysisPipeline
from .component_queries import ComponentQueries
from .errors import (
    HyperspaceNotFoundError,
    OverviewInProgressError,  # noqa: F401  re-exported
    ServiceError,
    SourceNotAvailableError,
    SpaceBusyError,  # noqa: F401  re-exported
    SpaceNotFoundError,
)
from .git_access import (  # noqa: F401  re-exported
    _GIT_SUBPROCESS_ENV, _embedded_url_token, build_git_env, lookup_repo_visibility,
    resolve_git_auth,
)
from .git_url_policy import (  # noqa: F401  re-exported
    ALLOWED_GIT_URL_SCHEMES, _host_in_allowlist, agent_hopper_enabled, allowed_git_hosts,
    business_relevance_enabled, git_private_addresses_allowed, git_url_credentials_allowed,
    overview_generation_enabled, validate_git_host, validate_git_url, zip_upload_enabled,
)
from .hyperspace_overview import HyperspaceOverviews
from .hyperspaces import QUERYABLE_STATUSES, Hyperspaces  # noqa: F401  re-exported
from .outbound_address_policy import (  # noqa: F401  re-exported
    _blocked_address_category, _resolve_host_addresses,
)
from .pipeline_pool import pipeline_pool  # noqa: F401  re-exported
from .source_acquisition import SourceAcquisition
from .space_catalog import SpaceCatalog, SpaceLanguageSettingsView
from .space_context import SpaceContext
from .space_lock import RunControl, SpaceLock
from .space_ids import (  # noqa: F401  re-exported
    _slugify_to_space_id, generate_space_id, generate_space_id_from_name, generate_unique_space_id,
)
from .space_overview import SpaceOverviews
from .space_runs import SpaceRuns
from .space_settings import SpaceSettings
from .space_status_store import SpaceStatusStore
from .space_status_view import SpaceStatusView
from .upload_intake import UploadIntake, _is_git_dir_member, safe_extract_zip  # noqa: F401  re-exported

# The local source cache (root path, scratch-directory conventions, startup sweep) lives in
# source_provider. These names are re-exported because refresh_orchestrator and api/app
# already import them from here.
from .source_provider import (
    SOURCE_CACHE_ROOT,
    WORK_DIR_ANALYSIS,
    WORK_DIR_REFRESH,
    SourceCodeProvider,
    sweep_source_cache_scratch,
)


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
        self.schedules = refresh_schedules.ScheduleStore(self)
        self.settings = SpaceSettings(self)
        self.catalog = SpaceCatalog(self)
        self.status_store = SpaceStatusStore(self)
        self.context = SpaceContext(self)

    @cached_property
    def space_lock(self) -> SpaceLock:
        """Built on first use: the bucket it needs is not configured in every unit-test service."""
        return SpaceLock.from_config(self.kb_manager)

    audit = cached_property(lambda self: audit_log.AuditLog.from_config(self.kb_manager))
    chats = cached_property(lambda self: chat_sessions.ChatSessions.from_config(self.kb_manager))

    def _load_context(self, space_id: str) -> AnalysisContext:
        return self.context._load_context(space_id)

    def _get_current_etag(self, space_id: str) -> str | None:
        return self.context._get_current_etag(space_id)

    def invalidate_context(self, space_id: str) -> None:
        self.context.invalidate_context(space_id)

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
        return self.context._source_s3_key(space_id)

    def read_source(self, space_id: str, rel_path: str) -> str:
        return self.context.read_source(space_id, rel_path)

    def list_source(self, space_id: str, rel_path: str = "") -> list[tuple[str, bool]]:
        return self.context.list_source(space_id, rel_path)

    def ensure_source_local(self, space_id: str) -> Path:
        return self.context.ensure_source_local(space_id)

    def source_subdir(self, space_id: str, rel_path: str = "") -> Path:
        return self.context.source_subdir(space_id, rel_path)

    def list_spaces(self) -> list[dict[str, Any]]:
        return self.catalog.list_spaces()

    def get_space(self, space_id: str) -> dict[str, Any]:
        return self.catalog.get_space(space_id)

    async def delete_space(self, space_id: str) -> dict[str, Any]:
        return await self.catalog.delete_space(space_id)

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

    def _read_status_with_etag(self, space_id: str) -> tuple[dict[str, Any] | None, str | None]:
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

    def _run_pipeline(
        self,
        space_id: str,
        source_dir: Path,
        summarize: bool,
        omit_low_business_relevance: bool,
        acquire_source: Callable[[], dict[str, Any] | None],
        control: RunControl | None = None,
    ) -> None:
        self.analysis_pipeline._run_pipeline(
            space_id, source_dir, summarize, omit_low_business_relevance, acquire_source, control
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

    def _run_space_overview(self, space_id: str) -> dict[str, Any] | None:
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

    def refresh_space(
        self, space_id: str, actor: str | None = None, actor_sub: str | None = None
    ) -> dict[str, Any]:
        return self.space_runs.refresh_space(space_id, actor, actor_sub)

    def _run_refresh_pipeline(
        self,
        space_id: str,
        prior_status: dict[str, Any],
        git_env: dict[str, str] | None = None,
        control: RunControl | None = None,
    ) -> None:
        self.space_runs._run_refresh_pipeline(space_id, prior_status, git_env, control)

    def _fail_in_progress_refresh_steps(self, status: dict[str, Any], now_iso: str) -> None:
        self.space_runs._fail_in_progress_refresh_steps(status, now_iso)

    def _upload_s3_key(self, space_id: str) -> str:
        return self.upload_intake._upload_s3_key(space_id)

    def _max_upload_bytes(self) -> int:
        return self.upload_intake._max_upload_bytes()

    def _max_extract_bytes(self) -> int:
        return self.upload_intake._max_extract_bytes()

    def _generate_unique_space_id(
        self, raw: str, from_git_url: bool = False, max_attempts: int = 5
    ) -> str:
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

    def get_global_metrics(self, spaces: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return self.status_view.get_global_metrics(spaces)

    def get_knowledge_base_raw(self, space_id: str) -> dict[str, Any]:
        return self.component_queries.get_knowledge_base_raw(space_id)

    def _vector_keys_for_space(self, space_id: str) -> list[str]:
        return self.component_queries.vector_keys_for_space(space_id)

    def find_component(self, space_id: str, name: str) -> dict[str, Any] | None:
        return self.component_queries.find_component(space_id, name)

    def _read_component_source(self, space_id: str, ctx: AnalysisContext, comp) -> str | None:
        return self.component_queries.read_component_source(space_id, ctx, comp)

    def get_vector_description(self, space_id: str, component_id: str) -> str | None:
        return self.component_queries.get_vector_description(space_id, component_id)

    def get_vector_descriptions(self, space_id: str, component_ids: list[str]) -> dict[str, str]:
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

    def get_max_depth(self, space_id: str) -> int:
        return self.component_queries.get_max_depth(space_id)

    def get_call_depths(self, space_id: str) -> dict[str, int]:
        return self.component_queries.get_call_depths(space_id)

    def get_components_by_depth(self, space_id: str, depth: int) -> list[str]:
        return self.component_queries.get_components_by_depth(space_id, depth)

    def get_business_relevance_tier(self, space_id: str, component_id: str) -> str | None:
        return self.component_queries.get_business_relevance_tier(space_id, component_id)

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

    def get_hyperspace_overview_document(self, hyperspace_id: str, doc_key: str) -> str:
        return self.hyperspace_overviews.get_hyperspace_overview_document(hyperspace_id, doc_key)

    def start_hyperspace_overview_generation(self, hyperspace_id: str) -> dict[str, Any]:
        return self.hyperspace_overviews.start_hyperspace_overview_generation(hyperspace_id)

    def _run_hyperspace_overview(self, hyperspace_id: str) -> dict[str, Any] | None:
        return self.hyperspace_overviews.run_hyperspace_overview(hyperspace_id)


# ── exceptions: defined in service/errors.py and re-exported here. They moved so
# source_provider can raise them without an import cycle; the re-export keeps
# "from ...service.codekb_service import ServiceError" working for the API routes.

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
