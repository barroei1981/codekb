"""Space export: the components and overview of a readable space as one JSON or Markdown file.

The knowledge base is read once; the file is produced one component at a time, so a large space
is never held as a single string. Every failure a caller can act on is raised before the first
chunk is returned, so the route can still answer with a status code.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ..analysis.git_ops import redact_git_url
from ..core.logging_utils import get_logger
from ..vector.space_overview_generator import OVERVIEW_DOCUMENTS
from .errors import ServiceError, SpaceNotFoundError
from .hyperspaces import QUERYABLE_STATUSES

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)

EXPORT_SCHEMA_VERSION = "codekb.export.v1"
NOT_READY_MESSAGE = "The space is not ready to export."


class ExportNotReadyError(ServiceError):
    """The space's analysis has not produced a knowledge base that can be exported."""

    def __init__(self) -> None:
        super().__init__(NOT_READY_MESSAGE, status_code=409)


@dataclass(frozen=True)
class _SpaceContent:
    space_id: str
    space_name: str
    source_directory: str
    space: dict[str, Any]
    overview: dict[str, str | None]
    components: list[dict[str, Any]]
    descriptions: dict[str, str]


class SpaceExport:
    """Streams a space's knowledge base as versioned JSON or as Markdown."""

    def __init__(self, facade: "CodeKBService") -> None:
        self._facade = facade

    def json_chunks(self, space_id: str) -> Iterator[bytes]:
        content = self._load(space_id)
        return self._timed(content, "json", self._json_stream(content))

    def markdown_chunks(self, space_id: str) -> Iterator[bytes]:
        content = self._load(space_id)
        return self._timed(content, "md", self._markdown_stream(content))

    def _load(self, space_id: str) -> _SpaceContent:
        status = self._facade.read_status(space_id)
        if status is None:
            raise SpaceNotFoundError(space_id)
        knowledge_base = self._facade.get_knowledge_base_raw(space_id)
        if status.get("status") not in QUERYABLE_STATUSES:
            raise ExportNotReadyError()
        components = knowledge_base["components"]
        return _SpaceContent(
            space_id=space_id,
            space_name=status.get("space_name") or space_id,
            source_directory=knowledge_base.get("source_directory", ""),
            space={
                "space_id": space_id,
                "space_name": status.get("space_name"),
                "git_url": redact_git_url(status.get("git_url")),
                "git_commit_hash": status.get("git_commit_hash"),
                "languages": status.get("languages", []),
                "component_count": len(components),
            },
            overview={
                document["key"]: self._overview_document(space_id, document["key"])
                for document in OVERVIEW_DOCUMENTS
            },
            components=components,
            descriptions=self._facade.get_vector_descriptions(
                space_id, [component["id"] for component in components]
            ),
        )

    def _overview_document(self, space_id: str, document_key: str) -> str | None:
        try:
            return self._facade.get_space_overview_document(space_id, document_key)
        except SpaceNotFoundError:
            return None

    def _timed(
        self, content: _SpaceContent, export_format: str, chunks: Iterator[bytes]
    ) -> Iterator[bytes]:
        started = time.perf_counter()
        yield from chunks
        logger.info(
            "space exported",
            extra={
                "space_id": content.space_id,
                "format": export_format,
                "component_count": len(content.components),
                "duration_s": round(time.perf_counter() - started, 3),
            },
        )

    @staticmethod
    def _repository_path(content: _SpaceContent, component: dict[str, Any]) -> str:
        """Path relative to the analysed source directory, so no server path reaches the file."""
        root = content.source_directory.rstrip("/") + "/"
        file_path = component["file_path"]
        return (
            file_path[len(root) :]
            if content.source_directory and file_path.startswith(root)
            else file_path
        )

    def _json_stream(self, content: _SpaceContent) -> Iterator[bytes]:
        header = {
            "schema_version": EXPORT_SCHEMA_VERSION,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "space": content.space,
            "overview": content.overview,
        }
        yield (json.dumps(header)[:-1] + ', "components": [').encode("utf-8")
        for position, component in enumerate(content.components):
            description = content.descriptions.get(component["id"])
            entry = {**component, "description": description} if description else component
            yield (("," if position else "") + json.dumps(entry)).encode("utf-8")
        yield b"]}"

    def _markdown_stream(self, content: _SpaceContent) -> Iterator[bytes]:
        yield f"# {content.space_name}\n\n".encode("utf-8")
        for document in OVERVIEW_DOCUMENTS:
            markdown = content.overview[document["key"]]
            if markdown is not None:
                yield f"## {document['title']}\n\n{markdown.strip()}\n\n".encode("utf-8")
        yield b"## Components\n\n"
        by_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for component in content.components:
            by_file[self._repository_path(content, component)].append(component)
        for file_path in sorted(by_file):
            yield f"### {file_path}\n\n".encode("utf-8")
            for component in sorted(
                by_file[file_path], key=lambda entry: (entry["line_number"], entry["id"])
            ):
                description = " ".join(content.descriptions.get(component["id"], "").split())
                yield (
                    f"- {component['type']} `{component['id']}` "
                    f"(lines {component['line_number']}-{component['end_line_number']}): "
                    f"{description}\n"
                ).encode("utf-8")
            yield b"\n"
