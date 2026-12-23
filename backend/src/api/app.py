"""FastAPI application for CodeKB REST API.

Local dev (API only):  uvicorn codekb.api.app:app --reload --port 8000
Local dev (UI + API):  cd web && npm run dev  (proxies /api → localhost:8000)
AWS:                   ECS Fargate running the same uvicorn command
"""

import logging
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from opentelemetry.semconv.attributes.error_attributes import ERROR_TYPE
from opentelemetry.semconv.attributes.http_attributes import (
    HTTP_REQUEST_METHOD,
    HTTP_RESPONSE_STATUS_CODE,
    HTTP_ROUTE,
)
from opentelemetry.semconv.attributes.url_attributes import URL_PATH

from .lifespan import lifespan
from .oauth_relay import (  # noqa: F401  (the redirect helpers stay importable from here)
    _LOOPBACK_HOSTS,
    _is_redirect_allowed,
    _safe_base_url,
    _trusted_request_hosts,
    register_oauth_relay,
)
from .routers import register_routers
from ..mcp.server import get_mcp_app
from ..service.errors import PipelineCapacityError
from ..core.logging_utils import (
    setup_logging,
    format_payload,
)
from ..core.config import load_config, get_config
from ..agent.prompts import validate_agent_customisation
from ..core.bedrock_guardrail import validate_guardrail_config
from ..core.llm_startup_check import validate_llm_settings
from ..core.model_client import validate_gateway_config
from ..gitcreds.providers import validate_provider_config
from ..authz.errors import (
    AuthorizationUnavailable,
    AuthzError,
    CredentialExpired,
    HyperspaceAccessDenied,
)
from .auth import (
    get_current_user,
    git_creds_url,
    is_auth_enforced,
    is_auth_misconfigured,
    is_mcp_oauth_configured,
    is_mcp_path,
    is_protected_path,
    is_public_path,
    get_cognito_config,
)

# Initialize config and logging
load_config()
setup_logging()
logger = logging.getLogger("codekb.api")

# Reject an unusable git-provider list here, while the process is still starting.
validate_provider_config()

# Refuse to boot on a half-configured guardrail; warn if it's disabled entirely.
validate_guardrail_config()

# Refuse to boot on LLM settings CodeKB can tell are invalid (no model, a bad
# max_tokens). Whether the model accepts them is probed in lifespan.
_LLM_SETTINGS = validate_llm_settings()

# Refuse to boot when an AI gateway is configured but would carry text without the
# guardrail, or its URL, protocol or key variable is unusable. No-op when it is off.
validate_gateway_config()

# Refuse to boot on invalid Agent Hopper instructions or vocabulary.
validate_agent_customisation()

# Refuse an unsafe authorization config. No-op when the switch is off.
from ..authz.startup import validate_authz_startup  # noqa: E402

validate_authz_startup()


app = FastAPI(
    title="CodeKB API",
    description="REST API for CodeKB space management (Cloudscape Web UI backend)",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    # CodeKB sets up its own OpenTelemetry log export (core.observability) and
    # does no tracing. FastAPI's built-in telemetry would otherwise export spans
    # whose url.query carries OAuth codes, and records that skip log redaction.
    telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False},
)
app.state.llm_settings = _LLM_SETTINGS


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Catch-all for unhandled exceptions — return JSON instead of HTML 500."""
    logger.error(
        f"Unhandled exception on {request.method} {request.url.path}: {exc}", exc_info=True
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )


@app.exception_handler(AuthzError)
async def authz_exception_handler(request: Request, exc: AuthzError):
    """Map an authorization failure to its error code + HTTP status."""
    body: dict = {"error": exc.code, "message": str(exc)}
    headers: dict = {}
    if isinstance(exc, CredentialExpired):
        body["provider"] = exc.provider
        body["update_url"] = git_creds_url()
    elif isinstance(exc, HyperspaceAccessDenied):
        body["inaccessible_space_ids"] = exc.inaccessible_space_ids
    elif isinstance(exc, AuthorizationUnavailable):
        headers["Retry-After"] = str(exc.retry_after)
    return JSONResponse(status_code=exc.http_status, content=body, headers=headers)


@app.exception_handler(PipelineCapacityError)
async def pipeline_capacity_exception_handler(request: Request, exc: PipelineCapacityError):
    """Every pipeline slot on this process is busy: 429, retry later."""
    return JSONResponse(
        status_code=429,
        # "detail" is what the frontend's ApiError shows. "error" is a stable code,
        # as in the AuthzError bodies, so automation can tell this 429 apart from
        # one sent by a proxy or WAF.
        content={"error": "pipeline_capacity", "detail": str(exc)},
        headers={"Retry-After": str(exc.retry_after)},
    )


# Request headers that carry credentials; masked in the DEBUG request dump.
_SECRET_HEADERS = frozenset(
    {
        "authorization",
        "cookie",
        "x-api-key",
        "x-gitlab-token",
        "x-hub-signature",
        "x-hub-signature-256",
    }
)

# Query parameters that carry OAuth codes or tokens; masked in the request log.
_SENSITIVE_QUERY_PARAMS = frozenset({"code", "state", "token", "access_token", "id_token"})


def _loggable_query(request: Request) -> dict[str, str]:
    """Query parameters for the request log, with OAuth codes and tokens masked."""
    return {
        key: "<redacted>" if key.lower() in _SENSITIVE_QUERY_PARAMS else value
        for key, value in request.query_params.items()
    }


def _route_template(request: Request) -> str | None:
    """Matched route template. Absent for 404s and for the /mcp mount."""
    return getattr(request.scope.get("route"), "path_format", None)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Log every request with method, path, status, and timing.

    At DEBUG the full request and response bodies are dumped; at any other level
    a short preview keeps the log readable.
    """
    dump_bodies = logger.isEnabledFor(logging.DEBUG)
    start = time.time()
    # A webhook delivery is read by its route, which stops at its size cap; buffering it
    # here first would hold a body of any size in memory.
    is_webhook = request.url.path.startswith("/api/webhooks/")
    body = b"" if is_webhook else await request.body()

    # Paths whose request/response bodies carry credentials (OAuth tokens, auth
    # codes). Never log their bodies, whatever the level.
    sensitive_body = request.url.path.startswith("/oauth2/")

    if dump_bodies:
        # Headers are safe to dump at DEBUG, but redact obvious auth material.
        safe_headers = {
            k: ("<redacted>" if k.lower() in _SECRET_HEADERS else v)
            for k, v in request.headers.items()
        }
        logger.debug(
            "→ %s %s\n  query=%s\n  headers=%s\n  body=%s",
            request.method,
            request.url.path,
            _loggable_query(request),
            safe_headers,
            "<redacted>" if sensitive_body else (format_payload(body) if body else "(empty)"),
        )
    else:
        logger.debug(
            "→ %s %s  body=%s",
            request.method,
            request.url.path,
            "<redacted>"
            if sensitive_body
            else (body.decode(errors="replace")[:500] if body else "(empty)"),
        )

    # Exported as queryable fields by the OTel handler. Built before call_next so
    # the failure path can report them too. Names are semconv 0.65b0.
    log_attributes: dict[str, str | int | float] = {
        HTTP_REQUEST_METHOD: request.method,
        URL_PATH: request.url.path,
    }

    try:
        response = await call_next(request)
    except Exception as exc:
        elapsed = (time.time() - start) * 1000
        log_attributes[HTTP_RESPONSE_STATUS_CODE] = 500
        log_attributes[ERROR_TYPE] = type(exc).__name__
        log_attributes["codekb.http.server.duration_ms"] = round(elapsed, 1)
        if route := _route_template(request):
            log_attributes[HTTP_ROUTE] = route
        # ServerErrorMiddleware is outside this middleware, so failed requests would
        # otherwise be the only ones absent from the access log. The traceback comes
        # from unhandled_exception_handler, so no exc_info here.
        logger.error(
            "\u2190 %s %s \u2192 500  (%.0fms)",
            request.method,
            request.url.path,
            elapsed,
            extra=log_attributes,
        )
        raise

    elapsed = (time.time() - start) * 1000
    log_attributes[HTTP_RESPONSE_STATUS_CODE] = response.status_code
    # Not a semconv attribute — semconv defines duration only as a metric.
    log_attributes["codekb.http.server.duration_ms"] = round(elapsed, 1)
    if route := _route_template(request):
        log_attributes[HTTP_ROUTE] = route

    # Streaming responses pass through untouched. Draining body_iterator to log the
    # body would withhold the whole turn — the SSE agent chat and the MCP transport
    # mounted at /mcp deliver nothing until their generator finishes.
    is_streaming = "text/event-stream" in response.headers.get(
        "content-type", ""
    ).lower() or request.url.path.startswith("/mcp")

    # At DEBUG we buffer the response body to log it. This adds a small
    # latency cost, so it's opt-in only.
    if dump_bodies and not is_streaming:
        response_bytes = b""
        async for chunk in response.body_iterator:
            response_bytes += chunk
        logger.debug(
            "← %s %s → %d  (%.0fms)\n  response=%s",
            request.method,
            request.url.path,
            response.status_code,
            elapsed,
            "<redacted>"
            if sensitive_body
            else (format_payload(response_bytes) if response_bytes else "(empty)"),
            extra=log_attributes,
        )
        # Rebuild the response so FastAPI can deliver it to the client.
        from starlette.responses import Response as StarletteResponse

        new_response = StarletteResponse(
            content=response_bytes,
            status_code=response.status_code,
            headers=dict(response.headers),
            media_type=response.media_type,
        )
        return new_response

    logger.info(
        "← %s %s → %d  (%.0fms)",
        request.method,
        request.url.path,
        response.status_code,
        elapsed,
        extra=log_attributes,
    )
    return response


# ── Fail-closed middleware — blocks all protected requests when auth is misconfigured ──
# This fires when CODEKB_REQUIRE_AUTH=true (default) but Cognito env vars are missing
# or JWKS initialization failed. Prevents silent fail-open in production.
if is_auth_misconfigured():

    @app.middleware("http")
    async def block_misconfigured_auth(request: Request, call_next):
        path = request.url.path
        # Same protected-path test as enforce_auth — including /mcp exactly,
        # where MCP's streamable-HTTP clients post with no trailing slash.
        if is_protected_path(path):
            # Allow health check through so load balancers can detect the problem
            if path == "/api/health":
                return await call_next(request)
            logger.warning(f"Request blocked (auth misconfigured): {request.method} {path}")
            return JSONResponse(
                status_code=503,
                content={
                    "detail": "Service unavailable: authentication is required but could not be initialized. "
                },
            )
        return await call_next(request)

    logger.critical("Auth misconfigured — all /api/* and /mcp/* requests will return 503")


# Auth enforcement middleware — active when Cognito is configured.
# Rejects unauthenticated requests to /api/* and /mcp/* with 401.
# Identity is established ONLY via verified JWT (Bearer token).
if is_auth_enforced():
    _mcp_oauth = is_mcp_oauth_configured()
    _cognito_cfg = get_cognito_config() if _mcp_oauth else None

    @app.middleware("http")
    async def enforce_auth(request: Request, call_next):
        path = request.url.path
        # MCP's streamable-HTTP transport posts to /mcp exactly (no trailing
        # slash), so guard the exact path as well as the /mcp/ subtree — matching
        # only "/mcp/" would let an unauthenticated POST /mcp fall through to the
        # SPA branch below and skip enforcement entirely.
        mcp_request = is_mcp_path(path)

        # Skip auth for health check, OAuth metadata/endpoints, static assets, SPA routes, and OPTIONS
        if request.method == "OPTIONS" or is_public_path(path) or not is_protected_path(path):
            return await call_next(request)

        # Check for valid authentication (verified JWT only)
        user = get_current_user(request)
        if user is not None:
            return await call_next(request)

        # No valid token — return 401 with WWW-Authenticate for MCP OAuth discovery
        if mcp_request and _mcp_oauth:
            # Use configured public domain for the resource_metadata URL
            base_url = _safe_base_url(request, _cognito_cfg["public_base_url"])
            resource_metadata = f"{base_url}/.well-known/oauth-protected-resource"
            return JSONResponse(
                status_code=401,
                content={"error": "unauthorized", "message": "Authentication required"},
                headers={
                    "WWW-Authenticate": (
                        f'Bearer realm="CodeKB MCP", resource_metadata="{resource_metadata}"'
                    )
                },
            )

        return JSONResponse(status_code=401, content={"detail": "Authentication required"})

    logger.info("Auth enforcement middleware enabled")


# ── Security headers middleware — infra-independent, applies to every response ──
# The container serves the SPA document itself, so these headers protect the HTML
# no matter how the service is fronted (localhost, a customer reverse proxy, an
# ALB, or CloudFront). Values are config-driven (security.headers.*) so a
# deployment can tune or disable them via CODEKB_SECURITY_* env vars without a
# rebuild. Registered last so it runs outermost — headers are added even to auth
# rejections (401/503) produced by the middleware above.
_sec_headers_cfg = get_config("security.headers", {}) or {}
if _sec_headers_cfg.get("enabled", True):
    _csp_value = (_sec_headers_cfg.get("content_security_policy") or "").strip()

    # The SPA uploads a source zip by PUTting straight at a presigned S3 URL,
    # which is cross-origin — a bare `connect-src 'self'` blocks it outright. The
    # bucket differs per deployment, so derive the origin from the same
    # storage.s3 config that mints the presigned URLs rather than baking a domain
    # into the policy template. Grants that one origin, not all of S3.
    _s3_cfg = get_config("storage.s3", {}) or {}
    _s3_bucket = _s3_cfg.get("bucket_name", "")
    _s3_region = _s3_cfg.get("region", "")
    if _csp_value and _s3_bucket and _s3_region and "connect-src " in _csp_value:
        _s3_origin = f"https://{_s3_bucket}.s3.{_s3_region}.amazonaws.com"
        _csp_value = _csp_value.replace("connect-src ", f"connect-src {_s3_origin} ", 1)

    # When the hosted deployment uses Cognito, the SPA exchanges its authorization
    # code at the Cognito hosted-UI /oauth2/token endpoint — a cross-origin fetch.
    # Without that origin in connect-src the browser's CSP blocks the exchange with
    # "Refused to connect", the fetch throws "Failed to fetch", and sign-in hangs
    # on "Signing in…". Derived from the same authn.cognito config the backend uses
    # for its own OAuth calls, so it's exactly the origin the SPA talks to.
    _cognito_domain_url = (get_config("authn.cognito.domain_url", "") or "").strip().rstrip("/")
    if _csp_value and _cognito_domain_url and "connect-src " in _csp_value:
        _csp_value = _csp_value.replace("connect-src ", f"connect-src {_cognito_domain_url} ", 1)

    _csp_header_name = (
        "Content-Security-Policy-Report-Only"
        if _sec_headers_cfg.get("csp_report_only", False)
        else "Content-Security-Policy"
    )
    _hsts_value = (_sec_headers_cfg.get("hsts") or "").strip()

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        # Always-safe headers. setdefault() so a fronting proxy that sets a
        # stricter value wins instead of colliding.
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        # HSTS only takes effect over HTTPS; opt-in via config so we don't
        # impose it on a plain-HTTP or shared-domain deployment.
        if _hsts_value:
            response.headers.setdefault("Strict-Transport-Security", _hsts_value)
        # Full CSP is the document's XSS backstop — scope it to HTML so JSON and
        # streaming (MCP) responses aren't needlessly decorated.
        if _csp_value and response.headers.get("content-type", "").startswith("text/html"):
            response.headers.setdefault(_csp_header_name, _csp_value)
        return response

    logger.info(
        "Security headers middleware enabled (csp=%s, hsts=%s)",
        "report-only"
        if _sec_headers_cfg.get("csp_report_only", False)
        else ("on" if _csp_value else "off"),
        "on" if _hsts_value else "off",
    )


register_routers(app)

# Mount MCP server (streamable HTTP transport) at /mcp — protected by auth middleware above
app.mount("/mcp", get_mcp_app())


if is_mcp_oauth_configured():
    register_oauth_relay(app)


@app.get("/api/health", tags=["health"])
async def health() -> dict:
    """Health check (JSON)."""
    return {"service": "codekb-api", "version": "1.0.0", "status": "ok"}


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)


# Serve built React app (web/dist) if it exists.
# In local dev, use `npm run dev` in web/ instead (Vite proxies /api to here).
_web_dist = Path(__file__).resolve().parent.parent / "static" / "dist"
if _web_dist.is_dir():
    _index_html = _web_dist / "index.html"

    # SPA entry point
    @app.get("/", include_in_schema=False)
    async def spa_root():
        return FileResponse(str(_index_html))

    # Static assets (JS, CSS, images) — must be registered before the catch-all
    app.mount("/assets", StaticFiles(directory=str(_web_dist / "assets")), name="static")

    # Root-level assets from the frontend's public/ folder.
    _diagrams_dir = _web_dist / "diagrams"
    if _diagrams_dir.is_dir():
        app.mount("/diagrams", StaticFiles(directory=str(_diagrams_dir)), name="diagrams")

    # First path segment of every client-side route in frontend/src/App.tsx.
    # The catch-all serves the SPA shell only for these; any other path gets a
    # real 404 instead of index.html, so unauthenticated probes (/openapi.json,
    # /actuator, …) can't receive a 200 HTML response and be mistaken for an
    # exposed service. Keep in sync with the React Router routes.
    _SPA_ROUTE_PREFIXES = frozenset(
        {
            "",  # "/"
            "spaces",
            "create",
            "search",
            "settings",
            "git-creds",
            "agent",
            "hyperspaces",
            "docs",
            "auth",  # /auth/callback
        }
    )

    # SPA catch-all — must be registered LAST so it only matches paths no earlier
    # route or mount claimed. Serves index.html for known client-side routes so
    # React Router owns deep links and refreshes; every other path returns a real
    # 404 (JSON), never the SPA shell. GET-only: other methods keep 404ing.
    #
    # This replaces CloudFront's 404->index.html rewrite: with the container
    # serving the SPA directly, a deep link like /spaces/foo/overview would
    # otherwise 404. Unknown paths (including backend prefixes like api/, mcp,
    # oauth2/, .well-known/) fall through to a real 404 rather than being masked
    # by the SPA shell.
    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa_catch_all(full_path: str):
        if full_path.split("/", 1)[0] in _SPA_ROUTE_PREFIXES:
            return FileResponse(str(_index_html))
        return JSONResponse(status_code=404, content={"detail": "Not found"})


class _RootPathStripMiddleware:
    """Strip a fixed leading path segment that a fronting proxy prepends.

    The hosted deployment fronts the container with CloudFront at the origin
    root, so the backend is served the post-origin path ("/api/…", "/mcp/…") with
    no prefix and CODEKB_ROOT_PATH is left unset — this middleware is a
    pass-through there. It exists for a deployment that instead fronts the
    container under a fixed path prefix (e.g. a customer reverse proxy forwarding
    "/codekb/api/…"): set CODEKB_ROOT_PATH to that prefix and FastAPI keeps
    serving at "/" without coupling every route (and the SPA static mounts) to it.

    Wrapped OUTSIDE the FastAPI app so it runs before routing and before the auth
    / SPA-catch-all middlewares, which then see the already-stripped path. A no-op
    when CODEKB_ROOT_PATH is unset — only requests actually carrying the prefix
    are rewritten.
    """

    def __init__(self, app, prefix: str):
        self.app = app
        self.prefix = "/" + prefix.strip("/") if prefix.strip("/") else ""

    async def __call__(self, scope, receive, send):
        if self.prefix and scope.get("type") == "http":
            path = scope.get("path", "")
            if path == self.prefix or path.startswith(self.prefix + "/"):
                scope = dict(scope)
                scope["path"] = path[len(self.prefix) :] or "/"
                scope["root_path"] = scope.get("root_path", "") + self.prefix
                raw = scope.get("raw_path")
                if isinstance(raw, (bytes, bytearray)):
                    # raw_path excludes the query string; strip the same prefix.
                    pbytes = self.prefix.encode()
                    if raw.startswith(pbytes):
                        scope["raw_path"] = raw[len(pbytes) :] or b"/"
        await self.app(scope, receive, send)


# ASGI entrypoint. The FastAPI instance above stays `app` for route/middleware
# registration and tests; uvicorn serves this wrapped object. When
# CODEKB_ROOT_PATH is empty the wrapper delegates straight through.
app = _RootPathStripMiddleware(app, get_config("server.root_path", ""))


def main() -> None:
    """Entry point for `codekb-api` script."""
    import uvicorn

    # Loopback by default: this dev entry point runs with reload on the host.
    # The container image starts uvicorn itself (see the Dockerfile), where the
    # published port is the boundary. Set CODEKB_BIND_HOST to bind elsewhere.
    host = get_config("server.bind_host", "127.0.0.1")
    port = int(get_config("server.bind_port", 8000))
    uvicorn.run("src.api.app:app", host=host, port=port, reload=True)
