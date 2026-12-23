"""Markdown design documents and ADRs: one component per file and per level 1 or 2 section.

No text of the document is stored on a component; readers take it from the source.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..core.models import Component, ComponentAttributes, ComponentType
from .base_parser import TextLanguageParser, TextParseOutput

_HEADING = re.compile(r"^(#{1,2})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_SIGNATURE_LENGTH = 200


def _sections(lines: list[str]) -> list[tuple[str, int, int]]:
    """Heading, first and last line of every level 1 and 2 section, outside code blocks."""
    headings: list[tuple[int, str, int]] = []
    fence = None
    for number, line in enumerate(lines, 1):
        if marker := _FENCE.match(line):
            fence = None if fence == marker[1] else fence or marker[1]
        elif fence is None and (heading := _HEADING.match(line)) and heading[2]:
            headings.append((len(heading[1]), heading[2], number))
    return [
        (
            title,
            first,
            next((start - 1 for other, _, start in headings[index + 1 :] if other <= level),
                 len(lines)),
        )
        for index, (level, title, first) in enumerate(headings)
    ]


class DocumentParser(TextLanguageParser):
    """Parses Markdown documents."""

    def parse_source(self, source_code: bytes, file_path: Path) -> TextParseOutput:
        lines = source_code.decode("utf-8-sig", errors="replace").splitlines()
        if not lines:
            return TextParseOutput([], [], [])
        components: list[Component] = []
        used: set[str] = set()
        for title, first, last in [(file_path.stem, 1, len(lines)), *_sections(lines)]:
            slug = re.sub(r"[^\w]+", "-", title.lower()).strip("-") or "section"
            name, count = slug, 1
            while name in used:
                count += 1
                name = f"{slug}-{count}"
            used.add(name)
            components.append(
                Component(
                    id=self.make_id(file_path, name),
                    type=ComponentType.DOCUMENT,
                    file_path=file_path,
                    line_number=first,
                    end_line_number=last,
                    language="markdown",
                    attributes=ComponentAttributes(
                        signature=title[:_SIGNATURE_LENGTH], line_count=last - first + 1
                    ),
                    parent_component=components[0].id if components else None,
                )
            )
        return TextParseOutput(components, [], [])
