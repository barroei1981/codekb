import json
from typing import Any


def dump_json(document: Any) -> str:
    return json.dumps(document, ensure_ascii=False, indent=2)


def render_tool_text(text: str, as_json: bool) -> str:
    """Text as the tool returned it; with as_json, always one valid JSON document."""
    if not as_json:
        return text
    try:
        return dump_json(json.loads(text))
    except ValueError:
        return dump_json({"text": text})


def render_spaces(spaces: list[dict[str, Any]], as_json: bool) -> str:
    if as_json:
        return dump_json({"total": len(spaces), "items": spaces})
    return "\n".join(
        f"{space['space_id']}  {space['space_name']}  {space['status']}" for space in spaces
    )


def render_error_json(code: int, message: str) -> str:
    return dump_json({"error": {"code": code, "message": message}})


def render_login(server_url: str, as_json: bool) -> str:
    return dump_json({"signed_in": server_url}) if as_json else f"Signed in to {server_url}"
