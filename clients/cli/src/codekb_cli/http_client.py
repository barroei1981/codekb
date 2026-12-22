import logging
from collections.abc import Mapping

import httpx

logger = logging.getLogger("codekb_cli")

SHORT_TIMEOUT_SECONDS = 10.0
MCP_TIMEOUT_SECONDS = 120.0


async def _log_request(request: httpx.Request) -> None:
    logger.info("%s %s", request.method, request.url.copy_with(query=None))


def new_http_client(
    *,
    timeout_seconds: float = SHORT_TIMEOUT_SECONDS,
    headers: Mapping[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=timeout_seconds,
        headers=dict(headers or {}),
        transport=transport,
        event_hooks={"request": [_log_request]},
    )
