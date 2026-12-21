"""Typing protocol for the state the refresh phase modules share.

Pure typing module: the phase modules receive the orchestrator as a RefreshContext.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

if TYPE_CHECKING:
    from ...core.file_utils import FileScanner
    from ...core.models import (
        Component,
        FileChange,
        KnowledgeBase,
        ParseFailureReport,
        RefreshPlan,
        RefreshResult,
    )
    from ...persistence.knowledge_base_manager import KnowledgeBaseManager
    from ...service.codekb_service import CodeKBService
    from ...vector.s3_vectors_client import S3VectorsClient


class RefreshContext(Protocol):
    """The RefreshOrchestrator attributes and helpers the phase modules use."""

    space_id: str
    prior_status: dict[str, Any]
    kb_manager: "KnowledgeBaseManager"
    vectors_client: "S3VectorsClient"
    codekb_service: "CodeKBService"
    git_ops: Any
    git_env: dict[str, Any] | None
    LANGUAGE_SET_FIELD: ClassVar[str]
    LANGUAGE_SET_RECORDED_AT_FIELD: ClassVar[str]
    _business_behavior_enabled: bool

    _clone_dir: Path | None
    _new_commit_hash: str | None
    _prior_commit_hash: str | None
    _file_changes: list[FileChange]
    _parsed_components: list[Component]
    _prior_kb: KnowledgeBase | None
    _refresh_plan: RefreshPlan | None
    _merged_components: list[Component]

    _parse_failure_reports: list[ParseFailureReport]
    _recorded_language_set: list[str] | None
    _current_language_set: list[str]
    _language_set_case: str
    _language_upgrade_languages: list[str]
    _injected_added_paths: frozenset[str]

    _dart_qualifier: Any | None
    _injected_part_paths: frozenset[str]
    _generated_files_excluded: dict[str, int]
    _generated_file_paths_excluded: set[str]
    _preloaded_prior_kb: KnowledgeBase | None

    _summarized_descriptions: dict[str, str]

    _vectors_upserted: int
    _vectors_deleted: int
    _vector_errors: list[str]
    _started_at: float
    _kb_committed: bool
    _removed_callables: frozenset[str]
    _stale_candidates: frozenset[str]
    _prior_tiers: dict[str, str | None]
    _promoted_ids: frozenset[str]
    _demoted_ids: frozenset[str]
    _demoted_with_vectors: frozenset[str]
    _parse_dropped_paths: frozenset[str]
    _caches_dropped: bool
    _refresh_errors: dict[str, str]
    _summarization_skipped: bool

    _refresh_token_usage: dict[str, Any] | None
    _refresh_region: str | None

    def _ensure_prior_kb(self) -> KnowledgeBase | None: ...

    def _space_scanner(self, languages: set[str] | None = None) -> FileScanner: ...

    def _compute_current_language_set(self) -> list[str]: ...

    def _read_recorded_language_set(self) -> list[str] | None: ...

    def _prior_kb_languages(self) -> set[str] | None: ...

    def _select_language_upgrade_files(
        self, clone_dir: Path, languages: list[str]
    ) -> tuple[list[str], dict[str, int]]: ...

    def _partition_generated_files(
        self, clone_dir: Path, candidates: list[str]
    ) -> tuple[list[str], dict[str, int], set[str]]: ...

    def _changed_dart_paths(self) -> list[str]: ...

    def _prepare_dart_library_qualification(self, clone_dir: Path) -> dict[str, Any] | None: ...

    def _rebase_merged_paths(self, *, to_absolute: bool) -> None: ...

    def _reachable_within(
        self, graph: dict[str, Any], roots: frozenset[str], max_hops: int
    ) -> set[str]: ...

    def _prompt_hops(self) -> int: ...

    def _widen_stale_callers(
        self, prior_call_graph: dict[str, Any], new_call_graph: dict[str, Any]
    ) -> None: ...

    def _score_business_relevance(self) -> None: ...

    def _source_cache_root(self) -> Path: ...

    def _analysis_work_dir(self) -> Path: ...

    def _is_git_dir_member(self, name: str) -> bool: ...

    def _whole_tree_totals(self, clone_dir: Path, components: list[Component]) -> dict[str, Any]: ...

    def _vector_count(self) -> int: ...

    def _demoted_vectors(self) -> frozenset[str]: ...

    def _drop_read_caches(self) -> Exception | None: ...

    def _result(self, duration_s: float) -> RefreshResult: ...

    def _space_statistics(self, kb: KnowledgeBase) -> dict[str, Any] | None: ...

    def _language_set_record_fields(self, *, swap_succeeded: bool) -> dict[str, Any]: ...

    def _inject_merged_context(self) -> None: ...

    def _add_undescribed_promoted(self, plan: RefreshPlan) -> RefreshPlan: ...

    @staticmethod
    def _build_reverse_call_graph(call_graph: dict[str, Any]) -> dict[str, list[str]]: ...
