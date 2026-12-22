from contextlib import asynccontextmanager

import httpx
import pytest
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.routing import Mount

from codekb_cli.errors import CliError
from codekb_cli.mcp_session import open_mcp_session

from .conftest import SERVER_URL

TOKEN = "good-token"


def build_server() -> FastMCP:
    server = FastMCP(
        "test-codekb",
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @server.tool()
    async def echo(space_id: str, count: int = 1) -> str:
        return f"{space_id}:{count}"

    @server.tool()
    async def explode() -> str:
        raise ValueError("boom")

    return server


@asynccontextmanager
async def running_server(status_for_other_requests: int | None = None):
    """The real FastMCP streamable-HTTP app behind a bearer check, served in-process."""
    server = build_server()
    mounted_app = Starlette(routes=[Mount("/mcp", app=server.streamable_http_app())])

    async def app(scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            if status_for_other_requests:
                await send(
                    {
                        "type": "http.response.start",
                        "status": status_for_other_requests,
                        "headers": [],
                    }
                )
                await send({"type": "http.response.body", "body": b""})
                return
            if headers.get(b"authorization") != f"Bearer {TOKEN}".encode():
                await send({"type": "http.response.start", "status": 401, "headers": []})
                await send({"type": "http.response.body", "body": b""})
                return
        await mounted_app(scope, receive, send)

    async with server.session_manager.run():
        yield httpx.ASGITransport(app=app)


async def test_session_lists_tool_schemas_and_calls_a_tool():
    async with running_server() as transport:
        async with open_mcp_session(SERVER_URL, TOKEN, transport) as session:
            schemas = await session.tool_input_schemas()
            result = await session.call_tool("echo", {"space_id": "alpha", "count": 2})
    assert set(schemas) == {"echo", "explode"}
    assert schemas["echo"]["required"] == ["space_id"]
    assert (result.text, result.is_error) == ("alpha:2", False)


async def test_tool_failure_is_reported_as_an_error_result():
    async with running_server() as transport:
        async with open_mcp_session(SERVER_URL, TOKEN, transport) as session:
            result = await session.call_tool("explode", {})
    assert result.is_error
    assert "boom" in result.text


async def test_rejected_token_is_exit_2():
    async with running_server() as transport:
        with pytest.raises(CliError) as refused:
            async with open_mcp_session(SERVER_URL, "wrong-token", transport):
                pass
    assert refused.value.code == 2


async def test_server_error_status_is_exit_3():
    async with running_server(status_for_other_requests=503) as transport:
        with pytest.raises(CliError) as failed:
            async with open_mcp_session(SERVER_URL, TOKEN, transport):
                pass
    assert failed.value.code == 3


async def test_connection_failure_is_exit_3():
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(CliError) as failed:
        async with open_mcp_session(SERVER_URL, TOKEN, httpx.MockTransport(unreachable)):
            pass
    assert failed.value.code == 3
