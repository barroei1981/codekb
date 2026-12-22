from collections.abc import Iterator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from codekb_cli.main import Environment
from codekb_cli.mcp_session import ToolResult

SERVER_URL = "https://codekb.example.com"


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch) -> Iterator[None]:
    monkeypatch.setenv("CODEKB_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CODEKB_TOKEN", raising=False)
    monkeypatch.delenv("CODEKB_URL", raising=False)
    yield


class FakeToolSession:
    def __init__(self, schemas: dict[str, dict[str, Any]], results: dict[str, list[ToolResult]]):
        self._schemas = schemas
        self._results = results
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def tool_input_schemas(self) -> dict[str, dict[str, Any]]:
        return self._schemas

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        self.calls.append((name, arguments))
        return self._results[name].pop(0)


class FakeEnvironment(Environment):
    """Serves a FakeToolSession in place of a real MCP connection and records the token."""

    def __init__(self, session: FakeToolSession):
        super().__init__()
        object.__setattr__(self, "session", session)
        object.__setattr__(self, "tokens_seen", [])

    @asynccontextmanager
    async def open_session(self, server_url: str, token: str):
        self.tokens_seen.append(token)
        yield self.session


SCHEMAS = {
    "list_spaces": {"properties": {"offset": {"type": "integer"}}},
    "get_stats": {
        "properties": {"space_id": {"type": "string"}, "raw_output": {"type": "boolean"}},
        "required": ["space_id"],
    },
    "find_component": {"properties": {"name": {"type": "string"}}, "required": ["name"]},
    "trace_flow": {
        "properties": {"component": {"type": "string"}, "depth": {"type": "integer"}},
        "required": ["component"],
    },
}


def ok(text: str) -> ToolResult:
    return ToolResult(text=text, is_error=False)


@pytest.fixture
def signed_in(monkeypatch):
    monkeypatch.setenv("CODEKB_URL", SERVER_URL)
    monkeypatch.setenv("CODEKB_TOKEN", "ci-token")
