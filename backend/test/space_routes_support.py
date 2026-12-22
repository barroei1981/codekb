"""A minimal app that mounts the real spaces router, for tests that exercise one route end to end."""

from contextlib import ExitStack
from unittest.mock import patch

from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.app import authz_exception_handler
from src.api.routes import spaces
from src.authz.errors import AuthzError


def client() -> TestClient:
    app = FastAPI()
    app.include_router(spaces.router, prefix="/api/spaces")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    return TestClient(app, raise_server_exceptions=False)


def signed_in_with_authorization(*, authorization_on: bool) -> ExitStack:
    stack = ExitStack()
    stack.enter_context(patch.object(auth_mod, "_REQUIRE_AUTH", False))
    stack.enter_context(patch("src.api.gates.require_authorization", return_value=authorization_on))
    stack.enter_context(
        patch("src.authz.repo_access.require_authorization", return_value=authorization_on)
    )
    return stack
