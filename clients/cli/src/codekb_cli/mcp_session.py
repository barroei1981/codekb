from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Protocol

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import McpError

from .errors import EXIT_AUTHENTICATION, EXIT_SERVER, CliError
from .http_client import MCP_TIMEOUT_SECONDS, new_http_client

MCP_PATH = "/mcp/mcp"
AUTHENTICATION_STATUS_CODES = {401, 403}


@dataclass(frozen=True)
class ToolResult:
    text: str
    is_error: bool


class McpToolSession(Protocol):
    async def tool_input_schemas(self) -> dict[str, dict[str, Any]]: ...

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult: ...


SessionOpener = Callable[[str, str], AbstractAsyncContextManager[McpToolSession]]


class _RemoteToolSession:
    def __init__(self, session: ClientSession):
        self._session = session

    async def tool_input_schemas(self) -> dict[str, dict[str, Any]]:
        tools = await self._session.list_tools()
        return {tool.name: tool.inputSchema for tool in tools.tools}

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        result = await self._session.call_tool(
            name, arguments, read_timeout_seconds=timedelta(seconds=MCP_TIMEOUT_SECONDS)
        )
        text = "\n".join(block.text for block in result.content if block.type == "text")
        return ToolResult(text=text, is_error=bool(result.isError))


def _flatten(error: BaseException) -> list[BaseException]:
    if isinstance(error, BaseExceptionGroup):
        return [leaf for member in error.exceptions for leaf in _flatten(member)]
    return [error]


def _to_cli_error(error: BaseException) -> CliError | None:
    for leaf in _flatten(error):
        if isinstance(leaf, CliError):
            return leaf
        if isinstance(leaf, httpx.HTTPStatusError):
            status = leaf.response.status_code
            if status in AUTHENTICATION_STATUS_CODES:
                return CliError(
                    EXIT_AUTHENTICATION, f"The server refused the token (status {status})"
                )
            return CliError(EXIT_SERVER, f"The server answered with status {status}")
        if isinstance(leaf, httpx.HTTPError):
            return CliError(EXIT_SERVER, f"Cannot reach the server: {type(leaf).__name__}")
        if isinstance(leaf, McpError):
            return CliError(EXIT_SERVER, f"MCP error: {leaf}")
    return None


@asynccontextmanager
async def open_mcp_session(
    server_url: str,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[McpToolSession]:
    """One streamable-HTTP MCP session with the bearer token; failures become CliError."""
    http_client = new_http_client(
        timeout_seconds=MCP_TIMEOUT_SECONDS,
        headers={"Authorization": f"Bearer {token}"},
        transport=transport,
    )
    try:
        async with http_client:
            async with streamable_http_client(server_url + MCP_PATH, http_client=http_client) as (
                read_stream,
                write_stream,
                _,
            ):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    yield _RemoteToolSession(session)
    except CliError:
        raise
    except BaseException as error:
        cli_error = _to_cli_error(error)
        if cli_error is None:
            raise
        raise cli_error from error
