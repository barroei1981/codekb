"""Salvages the descriptions of a model reply that is not valid JSON."""

import json
import re
from typing import Dict


def recover_truncated_json(json_str: str) -> Dict[str, str] | None:
    """Recover every well-formed "id":"desc" pair, skipping any broken one.

    The response is a flat {"id": "description"} object. It can be invalid two
    ways: end-truncation (cut mid-value when the model hits max_tokens) or a
    malformed pair in the middle (an unescaped quote inside a description
    closes the string early). A single whole-object parse loses everything in
    both cases.

    Instead, match each "key": "value" pair and parse it on its own, so one
    bad description never discards the rest: clean pairs are recovered intact
    and a broken pair contributes its text up to the stray quote. Spurious
    keys (quoted text inside prose that happens to look like a pair) are
    harmless — index_component_description rejects any key not in the catalog.
    """
    if not json_str or "{" not in json_str:
        return None

    # "key": "value", allowing escaped sequences; a value stops at the first
    # unescaped quote, which is exactly where a malformed description breaks.
    recovered: Dict[str, str] = {}
    for match in re.finditer(
        r'"([^"\\]*(?:\\.[^"\\]*)*)"\s*:\s*"([^"\\]*(?:\\.[^"\\]*)*)"',
        json_str,
    ):
        try:
            recovered.update(json.loads("{" + match.group(0) + "}", strict=False))
        except json.JSONDecodeError:
            continue

    return recovered or None
