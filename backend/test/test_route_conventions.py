"""Route conventions: which paths are public, and what the route table looks like.

The route table is pinned by a golden so that moving the router registration out of
``app.py`` cannot add, drop or re-prefix a route unnoticed.
"""

import ast
import inspect
import json
import re
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from fastapi.routing import APIRoute, iter_route_contexts

from src.api.auth import PUBLIC_PATHS, is_protected_path, is_public_path

AUTHORIZATION_GATES = frozenset(
    {"gate_read", "gate_write", "gate_repo_read", "require_deployment_permission"}
)
IDENTITY_CALLS = ("require_current_user(", "_require_sub(")

_NEW_RESOURCE = "creates a resource for the caller: no space exists yet to gate on"
_HYPERSPACE = "hyperspace access is decided in the handler from the caller's authorization context"
_OWN_DATA = "acts only on the caller's own data"
_SCOPED_RESULTS = "results are filtered to the spaces the caller can read"
_SCOPED_AGENT = "the agent is scoped to the spaces the caller can read"

# Routes that carry no authorization dependency. Each one must say why, and each one
# authenticates the caller in its handler. A new route belongs here only with a reason.
USER_SCOPED_ROUTES: dict[tuple[str, str], str] = {
    ("/api/spaces", "GET"): _SCOPED_RESULTS,
    ("/api/spaces", "POST"): "READ on the repository is checked in the handler by gate_repo_read",
    ("/api/spaces/git-branches", "GET"): "lists branches of a remote checked against the host list",
    ("/api/spaces/upload-url", "POST"): _NEW_RESOURCE,
    ("/api/spaces/upload", "POST"): _NEW_RESOURCE,
    ("/api/spaces/estimate/upload-url", "POST"): _NEW_RESOURCE,
    (
        "/api/spaces/estimate",
        "POST",
    ): "READ on the repository is checked in the handler by gate_repo_read",
    ("/api/spaces/estimates/{estimate_id}", "GET"): _OWN_DATA,
    ("/api/spaces/estimates/{estimate_id}", "DELETE"): _OWN_DATA,
    ("/api/metrics", "GET"): _SCOPED_RESULTS,
    ("/api/search", "GET"): _SCOPED_RESULTS,
    ("/api/agent/chat", "POST"): _SCOPED_AGENT,
    ("/api/agent/chat/stream", "POST"): _SCOPED_AGENT,
    ("/api/agent/chats", "GET"): _OWN_DATA,
    ("/api/agent/chats/{chat_id}", "GET"): _OWN_DATA,
    ("/api/agent/chats/{chat_id}", "DELETE"): _OWN_DATA,
    ("/api/hyperspaces", "GET"): _HYPERSPACE,
    ("/api/hyperspaces/proposals", "GET"): _HYPERSPACE,
    ("/api/hyperspaces/proposals/{proposal_id}/accept", "POST"): _HYPERSPACE,
    ("/api/hyperspaces/proposals/{proposal_id}/dismiss", "POST"): _HYPERSPACE,
    ("/api/hyperspaces", "POST"): _HYPERSPACE,
    ("/api/hyperspaces/{hyperspace_id}", "GET"): _HYPERSPACE,
    ("/api/hyperspaces/{hyperspace_id}", "PUT"): _HYPERSPACE,
    ("/api/hyperspaces/{hyperspace_id}", "DELETE"): _HYPERSPACE,
    ("/api/hyperspaces/{hyperspace_id}/generate-overview", "POST"): _HYPERSPACE,
    ("/api/hyperspaces/{hyperspace_id}/overview/{doc_key}", "GET"): _HYPERSPACE,
    ("/api/hyperspaces/{hyperspace_id}/impact", "POST"): _HYPERSPACE,
    ("/api/config", "GET"): "deployment settings, the same for every authenticated caller",
    ("/api/user-profile/gitcreds", "GET"): _OWN_DATA,
    ("/api/user-profile/gitcreds/{provider}", "PUT"): _OWN_DATA,
    ("/api/user-profile/gitcreds/{provider}", "DELETE"): _OWN_DATA,
    ("/api/user-profile/gitcreds/{provider}/test", "POST"): _OWN_DATA,
}

BACKEND_DIR = Path(__file__).resolve().parent.parent
ROUTES_GOLDEN = Path(__file__).parent / "fixtures" / "characterization" / "routes.json"


UI_ROUTE_PATHS = frozenset({"/", "/assets", "/diagrams", "/{full_path:path}"})


def route_table(application) -> list[list]:
    """Every route with its methods; ``iter_route_contexts`` unfolds the included routers."""
    return sorted(
        [route.path, sorted(getattr(route, "methods", None) or [])]
        for route in iter_route_contexts(application.routes)
    )


def declared_gate_names(dependant) -> set[str]:
    names = set()
    for sub_dependant in dependant.dependencies:
        names.add(getattr(sub_dependant.call, "__name__", ""))
        names |= declared_gate_names(sub_dependant)
    return names & AUTHORIZATION_GATES


def protected_api_routes(application):
    for route in iter_route_contexts(application.routes):
        if isinstance(route.original_route, APIRoute) and is_protected_path(route.path):
            for method in sorted(route.methods):
                yield route, method


def test_a_permission_gate_counts_as_a_declared_gate():
    from fastapi import APIRouter, Depends, FastAPI

    from src.api.gates import gate_permission
    from src.authz.deployment_permissions import AUDIT_READ

    router = APIRouter()

    @router.get("/api/probe", dependencies=[Depends(gate_permission(AUDIT_READ))])
    def probe() -> dict:
        return {}

    probe_app = FastAPI()
    probe_app.include_router(router)
    ((route, method),) = list(protected_api_routes(probe_app))
    assert (route.path, method) == ("/api/probe", "GET")
    assert declared_gate_names(route.dependant) == {"require_deployment_permission"}


def route_problem(route, method: str) -> str | None:
    gated = bool(declared_gate_names(route.dependant))
    listed = (route.path, method) in USER_SCOPED_ROUTES
    if gated and listed:
        return "declares a gate and is also listed as user-scoped"
    if not gated and not listed:
        return "declares no gate and is not listed in USER_SCOPED_ROUTES"
    if listed and not any(call in inspect.getsource(route.endpoint) for call in IDENTITY_CALLS):
        return "is user-scoped but its handler never authenticates the caller"
    return None


def test_every_api_route_declares_auth_and_permission():
    from src.api.app import app

    problems = []
    seen = set()
    for route, method in protected_api_routes(app.app):
        seen.add((route.path, method))
        problem = None if is_public_path(route.path) else route_problem(route, method)
        if problem:
            problems.append(f"{method} {route.path}: {problem}")
    stale = sorted(set(USER_SCOPED_ROUTES) - seen)
    problems += [
        f"{method} {path}: listed as user-scoped but no such route" for path, method in stale
    ]
    assert not problems, "\n".join(problems)


def test_route_table_unchanged_by_extraction():
    from src.api.app import app

    # A built UI adds its own routes; the golden pins the API whether or not one is present.
    api_routes = [entry for entry in route_table(app.app) if entry[0] not in UI_ROUTE_PATHS]
    assert api_routes == json.loads(ROUTES_GOLDEN.read_text(encoding="utf-8"))


def test_every_ui_page_path_is_served_by_the_built_app():
    from src.api.app import _SPA_ROUTE_PREFIXES

    app_tsx = Path(__file__).resolve().parents[2] / "frontend" / "src" / "App.tsx"
    page_paths = re.findall(r'path="(/[^"]*)"', app_tsx.read_text(encoding="utf-8"))
    assert page_paths
    unserved = sorted(
        {path for path in page_paths if path.split("/")[1] not in _SPA_ROUTE_PREFIXES}
    )
    assert not unserved, f"a reload of these pages returns 404: {unserved}"


def test_public_paths_are_exactly_listed():
    assert [(entry.prefix, entry.exact) for entry in PUBLIC_PATHS] == [
        ("/api/health", True),
        ("/.well-known/", False),
        ("/oauth2/", False),
        ("/api/webhooks/", False),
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
        ("/api/webhooks/github/space-1", True),
        ("/api/webhooks", False),
        ("/api/webhookz/github/space-1", False),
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


MUTATING_METHODS = frozenset({"PUT", "PATCH", "DELETE"})
MODULES_ALLOWED_TO_NAME_THE_AUDIT_PREFIX = frozenset(
    {"persistence/audit_store.py", "service/retention.py"}
)


def audit_mutation_routes(application) -> list[tuple[str, str]]:
    return [
        (route.path, method)
        for route, method in protected_api_routes(application)
        if route.path.startswith("/api/audit") and method in MUTATING_METHODS
    ]


def names_the_audit_prefix(source: str) -> bool:
    """Whether the module spells out the audit key prefix or uses its constant."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.startswith("audit/"):
                return True
        if isinstance(node, ast.Name) and node.id == "AUDIT_PREFIX":
            return True
        if isinstance(node, ast.alias) and node.name == "AUDIT_PREFIX":
            return True
        if isinstance(node, ast.Attribute) and node.attr == "AUDIT_PREFIX":
            return True
    return False


def test_no_route_updates_or_deletes_audit():
    from src.api.app import app

    assert audit_mutation_routes(app.app) == []


def test_the_route_scan_finds_a_delete_under_the_audit_path():
    from fastapi import FastAPI

    probe_app = FastAPI()

    @probe_app.delete("/api/audit/{entry_id}")
    def delete_entry(entry_id: str) -> dict:
        return {}

    assert audit_mutation_routes(probe_app) == [("/api/audit/{entry_id}", "DELETE")]


def test_only_the_audit_store_names_the_audit_prefix():
    source_root = BACKEND_DIR / "src"
    naming = {
        path.relative_to(source_root).as_posix()
        for path in source_root.rglob("*.py")
        if names_the_audit_prefix(path.read_text(encoding="utf-8"))
    }

    assert naming <= MODULES_ALLOWED_TO_NAME_THE_AUDIT_PREFIX
    assert "persistence/audit_store.py" in naming


@pytest.mark.parametrize(
    "source",
    ['KEY = "audit/2031/01/01/x.json"', "from x import AUDIT_PREFIX", "store.AUDIT_PREFIX"],
)
def test_the_prefix_scan_recognises_each_way_of_naming_it(source):
    assert names_the_audit_prefix(source)
