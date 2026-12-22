"""Route conventions: which paths are public, and what the route table looks like.

The route table is pinned by a golden so that moving the router registration out of
``app.py`` cannot add, drop or re-prefix a route unnoticed.
"""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from fastapi.routing import iter_route_contexts

from src.api.auth import PUBLIC_PATHS, is_public_path

BACKEND_DIR = Path(__file__).resolve().parent.parent
ROUTES_GOLDEN = Path(__file__).parent / "fixtures" / "characterization" / "routes.json"


def route_table(application) -> list[list]:
    """Every route with its methods; ``iter_route_contexts`` unfolds the included routers."""
    return sorted(
        [route.path, sorted(getattr(route, "methods", None) or [])]
        for route in iter_route_contexts(application.routes)
    )


def test_route_table_unchanged_by_extraction():
    from src.api.app import app

    assert route_table(app.app) == json.loads(ROUTES_GOLDEN.read_text(encoding="utf-8"))


def test_public_paths_are_exactly_listed():
    assert [(entry.prefix, entry.exact) for entry in PUBLIC_PATHS] == [
        ("/api/health", True),
        ("/.well-known/", False),
        ("/oauth2/", False),
    ]
    assert all(entry.reason for entry in PUBLIC_PATHS)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/api/health", True),
        ("/api/health/", False),
        ("/api/healthz", False),
        ("/.well-known/oauth-protected-resource", True),
        ("/.well-known", False),
        ("/oauth2/token", True),
        ("/oauth2x", False),
        ("/api/spaces", False),
        ("/mcp", False),
        ("/", False),
    ],
)
def test_is_public_path(path, expected):
    assert is_public_path(path) is expected


_ANONYMOUS_PROBE = textwrap.dedent(
    """
    import json
    from starlette.testclient import TestClient
    from src.api import auth
    from src.api.app import app

    assert auth.is_auth_enforced()
    with TestClient(app) as client:
        results = {
            "GET /api/spaces": client.get("/api/spaces").status_code,
            "GET /api/config": client.get("/api/config").status_code,
            "GET /api/health": client.get("/api/health").status_code,
        }
    print("RESULTS=" + json.dumps(results))
    """
)


def test_unauthenticated_requests_still_refused_after_router_move():
    pytest.importorskip("jwt")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("CODEKB_COGNITO_") and key != "CODEKB_REQUIRE_AUTH"
    }
    env.update(
        CODEKB_REQUIRE_AUTHENTICATION="true",
        CODEKB_COGNITO_USER_POOL_ID="us-east-1_RouteProbe",
        CODEKB_COGNITO_APP_CLIENT_IDS="route-probe-client",
        PYTHONPATH=str(BACKEND_DIR),
        OTEL_LOGS_EXPORTER=env.get("OTEL_LOGS_EXPORTER", "none"),
        CODEKB_BEDROCK_GUARDRAIL_ENABLED=env.get("CODEKB_BEDROCK_GUARDRAIL_ENABLED", "false"),
        CODEKB_LLM_STARTUP_CHECK=env.get("CODEKB_LLM_STARTUP_CHECK", "false"),
    )
    proc = subprocess.run(
        [sys.executable, "-c", _ANONYMOUS_PROBE],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULTS=")), None)
    assert line, f"probe failed (rc={proc.returncode}):\n{proc.stderr[-3000:]}"
    assert json.loads(line[len("RESULTS=") :]) == {
        "GET /api/spaces": 401,
        "GET /api/config": 401,
        "GET /api/health": 200,
    }
