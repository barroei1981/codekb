"""Vue single-file components, read through their ``<script>`` and ``<script setup>`` blocks.

Every byte outside a script block becomes a space and line breaks are kept, so the TypeScript
grammar sees only the script and its offsets and line numbers are those of the ``.vue`` file.
"""

import logging
import re
from pathlib import Path
from typing import Any, List, Literal, NamedTuple

import tree_sitter_typescript
from tree_sitter import Language, Parser

from ..core.models import Component
from .base_parser import PreparedSource
from .typescript_parser import TypeScriptParser

logger = logging.getLogger(__name__)

_COMMENT_OR_SCRIPT = re.compile(
    rb"<!--|<script(?=[\s/>])(?P<attributes>(?:[^>\"']|\"[^\"]*\"|'[^']*')*)>", re.IGNORECASE
)
_CLOSING_TAG = re.compile(rb"</script\s*>", re.IGNORECASE)
_LANG_ATTRIBUTE = re.compile(rb"\blang\s*=\s*[\"']?(tsx|ts|jsx|js)\b", re.IGNORECASE)
_NOT_A_LINE_BREAK = re.compile(rb"[^\r\n]")


class VueScript(NamedTuple):
    """The script of a single-file component, the rest of the file blanked."""

    source: bytes
    lang: Literal["ts", "tsx", "js", "jsx"]
    block_count: int
    unterminated: bool


def blank_outside_script(source: bytes) -> VueScript:
    """Blank everything but the script blocks; a commented-out block stays blank."""
    blanked = bytearray(_NOT_A_LINE_BREAK.sub(b" ", source))
    languages: List[str] = []
    block_count = 0
    unterminated = False
    position = 0
    while opening := _COMMENT_OR_SCRIPT.search(source, position):
        attributes = opening.group("attributes")
        if attributes is None:
            comment_end = source.find(b"-->", opening.end())
            position = len(source) if comment_end < 0 else comment_end + 3
            continue
        position = opening.end()
        if attributes.rstrip().endswith(b"/"):
            continue
        closing = _CLOSING_TAG.search(source, position)
        if closing is None:
            unterminated = True
            break
        blanked[position : closing.start()] = source[position : closing.start()]
        position = closing.end()
        block_count += 1
        if declared := _LANG_ATTRIBUTE.search(attributes):
            languages.append(declared.group(1).decode().lower())
    lang: Literal["ts", "tsx", "js", "jsx"] = next(
        (name for name in ("tsx", "jsx", "ts") if name in languages), "js"
    )
    return VueScript(bytes(blanked), lang, block_count, unterminated)


class VueParser(TypeScriptParser):
    """The TypeScript parser applied to the script blocks of a ``.vue`` file."""

    def __init__(self) -> None:
        self._tsx_parser = Parser(Language(tree_sitter_typescript.language_tsx()))

    def prepare_source(self, source_code: bytes) -> PreparedSource:
        script = blank_outside_script(source_code)
        logger.debug("vue blocks=%d lang=%s", script.block_count, script.lang)
        return PreparedSource(
            script.source,
            self._tsx_parser if script.lang in ("tsx", "jsx") else None,
            ["unterminated script block"] if script.unterminated else [],
        )

    def extract_components(
        self, root_node: Any, source_code: bytes, file_path: Path
    ) -> List[Component]:
        components = super().extract_components(root_node, source_code, file_path)
        for component in components:
            component.language = "vue"
        return components
