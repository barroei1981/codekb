"""Component queries: catalog lookups, call graphs, flow analysis and semantic search of a space."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..analysis.orchestrator import AnalysisContext
from ..core.logging_utils import get_logger
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from ..flow.member_references import RECORDS_KEY
from .errors import SpaceNotFoundError
from .insight_shared import label_call_graph, label_dependencies, label_flow
from .source_provider import SourceCodeProvider

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)


class ComponentQueries:
    """Answers questions about a space's indexed components."""

    def __init__(
        self,
        facade: "CodeKBService",
        kb_manager: KnowledgeBaseManager,
        source_provider: SourceCodeProvider,
    ) -> None:
        self._facade = facade
        self.kb_manager = kb_manager
        self.source_provider = source_provider

    def get_knowledge_base_raw(self, space_id: str) -> dict[str, Any]:
        """Return the raw knowledge_base.json content without deserializing into objects."""
        bucket_name = self.kb_manager._get_s3_bucket()
        key = self.kb_manager._get_s3_key(space_id)
        try:
            resp = self.kb_manager.s3_client.get_object(Bucket=bucket_name, Key=key)
            return json.loads(resp["Body"].read().decode("utf-8"))
        except Exception:
            raise SpaceNotFoundError(space_id)

    def vector_keys_for_space(self, space_id: str) -> list[str]:
        """Reconstruct a space's vector keys from its knowledge_base.json."""
        if not self.kb_manager._exists(space_id):
            logger.info(
                f"No knowledge_base.json for '{space_id}' (no committed KB) — "
                f"zero vector keys; delete proceeds."
            )
            return []
        kb = self._facade.get_knowledge_base_raw(space_id)
        prefix = f"{space_id}::"
        keys: list[str] = []
        for component in kb["components"]:
            component_id = component["id"]
            if not component_id.startswith(prefix):
                logger.error(
                    f"Vector key reconstruction for '{space_id}': component id "
                    f"'{component_id}' does not start with the '{prefix}' prefix "
                    f"— SKIPPING (cross-tenant guard; not added to the delete list)."
                )
                continue
            keys.append(component_id)
        return keys

    def find_component(self, space_id: str, name: str) -> dict[str, Any] | None:
        """Find a component by exact name."""
        ctx = self._facade._load_context(space_id)
        comp = ctx.catalog.find_component(name)
        if not comp:
            return None
        result = comp.to_dict()
        source_code = self._facade._read_component_source(space_id, ctx, comp)
        if source_code is not None:
            result["source_code"] = source_code
        return result

    def read_component_source(self, space_id: str, ctx: AnalysisContext, comp) -> str | None:
        """Read the exact source range for a component when source is available."""
        component_path = Path(comp.file_path)
        source_dir = Path(ctx.knowledge_base.source_directory)
        candidate_paths = [component_path]
        if not component_path.is_absolute():
            candidate_paths.append(source_dir / component_path)

        seen_paths: set[Path] = set()
        for path in candidate_paths:
            if path in seen_paths:
                continue
            seen_paths.add(path)
            try:
                if not path.is_file():
                    continue
                lines = path.read_text(errors="replace").splitlines()
                start = max(comp.line_number - 1, 0)
                end = min(comp.end_line_number, len(lines))
                return "\n".join(lines[start:end])
            except Exception as e:
                logger.debug(f"Could not read component source from {path}: {e}")

        try:
            rel_path = (
                component_path.resolve().relative_to(source_dir.resolve())
                if component_path.is_absolute()
                else component_path
            )
            # read_text hydrates and, if the tree is evicted between hydrating and
            # opening, re-hydrates and retries once — so disk pressure elsewhere
            # degrades this into a slower read rather than a missing snippet.
            lines = self.source_provider.read_text(space_id, str(rel_path)).splitlines()
            start = max(comp.line_number - 1, 0)
            end = min(comp.end_line_number, len(lines))
            return "\n".join(lines[start:end])
        except Exception as e:
            logger.debug(f"Could not read cached component source for {space_id}: {e}")
        return None

    def get_vector_description(self, space_id: str, component_id: str) -> str | None:
        """Fetch the AI-generated description from the vector store for a component."""
        try:
            from ..vector.s3_vectors_client import S3VectorsClient

            client = S3VectorsClient()
            vector = client.get_vector(component_id)
            if vector:
                return vector.get("metadata", {}).get("description")
            return None
        except Exception as e:
            logger.warning(f"Failed to fetch vector description for '{component_id}': {e}")
            return None

    def get_vector_descriptions(self, space_id: str, component_ids: list[str]) -> dict[str, str]:
        """Fetch AI-generated descriptions from the vector store for many components.

        Batched counterpart of get_vector_description, for callers that resolve a
        list (search / list). Returns ``{component_id: description}`` for ids that
        have a stored description; ids without one are omitted. Returns ``{}`` on
        error so the caller degrades to the catalog heuristic.
        """
        if not component_ids:
            return {}
        try:
            from ..vector.s3_vectors_client import S3VectorsClient

            client = S3VectorsClient()
            return client.get_descriptions(component_ids)
        except Exception as e:
            logger.warning(f"Failed to fetch vector descriptions for '{space_id}': {e}")
            return {}

    def _component_relevance_metadata(self, space_id: str, component_id: str) -> dict[str, Any]:
        """Return persisted business relevance metadata for a component."""
        try:
            ctx = self._facade._load_context(space_id)
            comp = ctx.catalog.find_component(component_id)
            if not comp:
                return {}
            behavior = comp.business_behavior
            metadata = {
                "business_relevance_score": behavior.business_relevance_score,
                "business_relevance_tier": behavior.business_relevance_tier,
                "business_relevance_reasons": behavior.business_relevance_reasons,
                "business_relevance_signals": behavior.business_relevance_signals,
                "business_relevance_contributions": behavior.business_relevance_contributions,
            }
            # An unscored component has no score or tier to report.
            return {key: value for key, value in metadata.items() if value is not None}
        except Exception as e:
            logger.debug(
                f"Could not load relevance metadata for '{component_id}' in '{space_id}': {e}"
            )
            return {}

    def _enrich_search_results_with_relevance(
        self, results: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Add catalog relevance metadata to vector search results when available."""
        for result in results:
            metadata = result.setdefault("metadata", {})
            if metadata.get("business_relevance_score") is not None:
                continue
            space_id = metadata.get("space_id")
            component_id = metadata.get("component_id") or result.get("key")
            if not space_id or not component_id:
                continue
            metadata.update(self._component_relevance_metadata(space_id, component_id))
        return results

    def search_components(
        self, space_id: str, pattern: str, component_type: str | None = None
    ) -> list[dict[str, Any]]:
        """Search components by wildcard pattern, optionally filtered by type.

        Args:
            space_id: Space to search.
            pattern: Wildcard name pattern (e.g. ``User*``).
            component_type: Restrict results to this type (function, class,
                method, variable, ...). Unknown types yield no results, matching
                ``list_components`` behaviour.
        """
        from ..core.models import ComponentType

        ctx = self._facade._load_context(space_id)
        results = ctx.catalog.search_components(pattern)
        if component_type:
            try:
                wanted = ComponentType(component_type.lower())
            except ValueError:
                logger.warning(f"Invalid component type: {component_type}")
                return []
            results = [c for c in results if c.type == wanted]
        return [c.to_dict() for c in results]

    def list_components(
        self, space_id: str, component_type: str | None = None
    ) -> list[dict[str, Any]]:
        """List all components, optionally filtered by type."""
        ctx = self._facade._load_context(space_id)
        if component_type:
            comps = ctx.catalog.get_components_by_type(component_type)
        else:
            comps = ctx.catalog.get_all_components()
        return [c.to_dict() for c in comps]

    def get_stats(self, space_id: str) -> dict[str, Any]:
        """Get codebase statistics for a space."""
        ctx = self._facade._load_context(space_id)
        return ctx.statistics

    def trace_flow(self, space_id: str, component: str, depth: int = 10) -> dict[str, Any] | None:
        """Trace execution flow from a component."""
        ctx = self._facade._load_context(space_id)
        comp = ctx.catalog.find_component(component)
        if not comp:
            return None
        flow = ctx.flow_analyzer.trace_execution_flow(comp.id, depth)
        return label_flow(ctx, flow.to_dict()) if flow else None

    def show_dependencies(self, space_id: str, component: str) -> dict[str, Any] | None:
        """Show dependencies for a component."""
        ctx = self._facade._load_context(space_id)
        comp = ctx.catalog.find_component(component)
        if not comp:
            return None
        deps = ctx.flow_analyzer.analyze_dependencies(comp.id)
        if not deps:
            return None
        records = ctx.knowledge_base.analysis_metadata.get(RECORDS_KEY, [])
        references = sorted(
            (record for record in records if record["source_id"] == comp.id),
            key=lambda record: record["line"],
        )
        return label_dependencies(ctx, {**deps.to_dict(), RECORDS_KEY: references})

    def get_call_graph_with_source(
        self, space_id: str, component_id: str, depth: int
    ) -> dict[str, Any] | None:
        """Build call graph with full source code for a component."""
        return self._facade.get_call_graph_with_source_diagnosed(space_id, component_id, depth)[0]

    def get_call_graph_with_source_diagnosed(
        self, space_id: str, component_id: str, depth: int
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Like ``get_call_graph_with_source`` but also returns WHY a build failed.

        Returns ``(graph, None)`` on success, or ``(None, reason)`` where ``reason``
        names the exact condition — component not in the catalog, a non-callable
        type, or the source tree being evicted mid-build. The reason is captured
        here, at build time, so a caller's warning reflects the actual cause even
        when a transient eviction has since resolved.
        """
        ctx = self._facade._load_context(space_id)
        comp = ctx.catalog.find_component(component_id)
        if not comp:
            return None, "component id not found in the catalog"
        from ..core.models import ComponentType

        if comp.type not in [ComponentType.FUNCTION, ComponentType.METHOD]:
            return None, f"component type '{comp.type.value}' is not a function or method"

        # Hydrate before the flow analyzer reads the files with raw open() calls; a
        # recycled container starts with an empty cache.
        #
        # This is the one reader that hydrates once and then opens many files itself,
        # so it cannot use the provider's retrying read_text. If the tree is evicted
        # part-way through the build the analyzer bakes "Error reading source" into the
        # returned bodies, so re-hydrate and rebuild once. If the tree is still gone
        # after that retry, return None rather than a graph whose source is error text:
        # a persistent absence is not eviction, and the caller cannot otherwise tell
        # degraded content from real content.
        for attempt in (1, 2):
            source_root = self.source_provider.source_root(space_id)
            result = ctx.flow_analyzer.build_call_graph_with_source(
                component_id, depth, source_root
            )
            if source_root.is_dir():
                return result and label_call_graph(ctx, result), None
            if attempt == 1:
                logger.info(
                    f"Source tree for '{space_id}' vanished while building a call graph "
                    f"(evicted under disk pressure); re-hydrating and rebuilding once"
                )
        return None, "source tree evicted from the disk cache during the build (disk pressure)"

    def get_max_depth(self, space_id: str) -> int:
        """Get maximum call depth in the call graph for a space."""
        ctx = self._facade._load_context(space_id)
        return ctx.flow_analyzer.get_max_depth()

    def get_call_depths(self, space_id: str) -> dict[str, int]:
        """Get call depths for all callable components in a space."""
        ctx = self._facade._load_context(space_id)
        return ctx.flow_analyzer.get_call_depths()

    def get_components_by_depth(self, space_id: str, depth: int) -> list[str]:
        """Get component IDs at a specific call depth."""
        ctx = self._facade._load_context(space_id)
        return ctx.flow_analyzer.get_components_by_depth(depth)

    def get_business_relevance_tier(self, space_id: str, component_id: str) -> str | None:
        """Return the computed business relevance tier for a component."""
        ctx = self._facade._load_context(space_id)
        comp = ctx.catalog.find_component(component_id)
        if not comp:
            return None
        return comp.business_behavior.business_relevance_tier

    def semantic_search(
        self, query: str, n_results: int | None = None, space_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Semantic search across component descriptions."""
        from ..vector.s3_vectors_client import S3VectorsClient

        logger.info(
            f"semantic_search: space_id={space_id or '<all>'}, n_results={n_results}, "
            f"query_len={len(query)}"
        )
        logger.debug(f"semantic_search query text: {query!r}")

        store = S3VectorsClient()
        if space_id:
            results = store.retrieve_with_metadata_filter(
                query, {"space_id": space_id}, top_k=n_results
            )
        else:
            # The "all spaces" $exists path is unscoped. With authorization on it
            # would read spaces the caller can't see, so it's only allowed off.
            from ..authz.startup import require_authorization

            if require_authorization():
                raise ValueError("semantic_search needs a space_id when authorization is on")
            results = store.retrieve_with_metadata_filter(
                query, {"space_id": {"$exists": True}}, top_k=n_results
            )
        self._enrich_search_results_with_relevance(results)
        logger.info(f"semantic_search: {len(results)} result(s) for space_id={space_id or '<all>'}")
        return results

    def global_semantic_search(
        self,
        query: str,
        n_results: int | None = None,
        space_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Semantic search across multiple (or all) spaces."""
        from ..vector.s3_vectors_client import S3VectorsClient

        scope = "<all spaces>" if not space_ids else f"{len(space_ids)} space(s)"
        logger.info(
            f"global_semantic_search: scope={scope}, n_results={n_results}, query_len={len(query)}"
        )
        logger.debug(
            f"global_semantic_search query text: {query!r}, resolved space_ids={space_ids}"
        )

        store = S3VectorsClient()
        if not space_ids:
            # No scope = search every space. With authz on that would leak
            # unreadable spaces, so it's refused (allowed only when authz is off).
            from ..authz.startup import require_authorization

            if require_authorization():
                raise ValueError(
                    "global_semantic_search needs an explicit scope when authorization is on"
                )
            results = store.retrieve_documents(query, top_k=n_results)
        else:
            # One $in query, or scatter-gather + merge when the scope exceeds the
            # per-query id cap. retrieve_scoped handles both.
            results = store.retrieve_scoped(query, space_ids, top_k=n_results)
        self._enrich_search_results_with_relevance(results)
        logger.info(f"global_semantic_search: {len(results)} result(s) (scope={scope})")
        return results

    def index_component_description(
        self, space_id: str, component_key: str, description: str
    ) -> str:
        """Store a business-level description of a component in the vector store."""
        from ..core.models import ComponentType
        from ..vector.s3_vectors_client import S3VectorsClient

        ctx = self._facade._load_context(space_id)
        comp = ctx.catalog.find_component(component_key)
        if not comp:
            return f"Component '{component_key}' not found in catalog."
        if comp.type not in (
            ComponentType.FUNCTION,
            ComponentType.METHOD,
            ComponentType.DOCUMENT,
            ComponentType.API_SPEC,
        ):
            return (
                f"Skipped '{component_key}': type '{comp.type.value}' is not a function or method."
            )

        store = S3VectorsClient()
        metadata = {
            "component_id": component_key,
            "description": description,
            "space_id": space_id,
            "type": comp.type.value,
            "file_path": self._facade._vector_file_path(space_id, comp.file_path),
            "line_number": comp.line_number,
            "business_relevance_score": comp.business_behavior.business_relevance_score,
            "business_relevance_tier": comp.business_behavior.business_relevance_tier,
            "business_relevance_reasons": comp.business_behavior.business_relevance_reasons,
        }
        # S3 Vectors metadata only supports strings, numbers, booleans, or
        # non-empty arrays of those primitives. Filter out incompatible values.
        metadata = {
            k: v
            for k, v in metadata.items()
            if v is not None and v != [] and not isinstance(v, dict)
        }
        # component_key is already {space_id}::-prefixed, so this vector key is
        # space-qualified as-is (not a bare component id).
        store.insert_document(component_key, description, metadata=metadata)
        return f"Stored description for '{component_key}'."
