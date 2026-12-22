import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

DEFAULT_CONFIG_DIR = "~/.config/codekb"
CREDENTIALS_FILE_NAME = "credentials.json"


@dataclass(frozen=True)
class StoredToken:
    client_id: str
    access_token: str
    refresh_token: str | None
    expires_at: datetime


def config_dir() -> Path:
    return Path(os.environ.get("CODEKB_CONFIG_DIR") or DEFAULT_CONFIG_DIR).expanduser()


def _credentials_path() -> Path:
    return config_dir() / CREDENTIALS_FILE_NAME


def _read_document() -> dict:
    try:
        return json.loads(_credentials_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def load_token(server_url: str) -> StoredToken | None:
    entry = _read_document().get("servers", {}).get(server_url)
    if not entry:
        return None
    try:
        return StoredToken(
            client_id=entry["client_id"],
            access_token=entry["access_token"],
            refresh_token=entry.get("refresh_token"),
            expires_at=datetime.fromisoformat(entry["expires_at"]),
        )
    except (KeyError, ValueError):
        return None


def load_default_server_url() -> str | None:
    return _read_document().get("default_url")


def save_token(server_url: str, token: StoredToken, *, make_default: bool = False) -> None:
    document = _read_document()
    document.setdefault("servers", {})[server_url] = {
        "client_id": token.client_id,
        "access_token": token.access_token,
        "refresh_token": token.refresh_token,
        "expires_at": token.expires_at.isoformat(),
    }
    if make_default:
        document["default_url"] = server_url
    _write_document(document)


def _write_document(document: dict) -> None:
    directory = config_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    path = _credentials_path()
    temporary_path = path.with_suffix(".tmp")
    descriptor = os.open(temporary_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(document, handle, indent=2)
    os.replace(temporary_path, path)
