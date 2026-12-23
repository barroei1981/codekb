"""Azure DevOps as a Git provider: hosts, visibility, permission listing and levels."""

import logging
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from src.analysis.errors import GitCommandError, RefreshFailed
from src.analysis.refresh_orchestrator import RefreshOrchestrator
from src.authz import ladder
from src.authz.repo_access import _map_level
from src.authz.repo_key import repo_key
from src.core.logging_utils import ConfigurationError
from src.gitcreds.azure_devops import AzureDevOpsProvider
from src.gitcreds.providers import (
    ProviderError,
    TokenInvalid,
    VisibilityError,
    get_provider,
    get_visibility,
    list_accessible_repos,
    saved_token_matches_repo,
    validate_provider_config,
)
from src.service import codekb_service
from test import codekb_service_characterization_support as support
from test.config_reload_support import set_env_and_reload_config

PAT = "azure-pat-secret"
PUBLIC_URL = "https://dev.azure.com/org/My%20Project/_git/repo"


class _Response:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("not JSON")
        return self._payload


def _repository(name, project="My Project", repo_id="r1"):
    return {"id": repo_id, "name": name, "project": {"id": "p1", "name": project}}


def _azure_get(repositories):
    def get(url, **kwargs):
        if url.endswith("/profiles/me"):
            return _Response(payload={"id": "member", "emailAddress": "dev@example.com"})
        if url.endswith("/_apis/accounts"):
            assert kwargs["params"]["memberId"] == "member"
            return _Response(payload={"value": [{"accountName": "Org"}]})
        assert url == "https://dev.azure.com/Org/_apis/git/repositories"
        return _Response(payload={"value": repositories})

    return get


@pytest.mark.parametrize(
    "host,expected",
    [
        ("dev.azure.com", True),
        ("Org.visualstudio.com", True),
        ("app.vssps.visualstudio.com", False),
        ("visualstudio.com", False),
        ("evildev.azure.com", False),
        ("github.com", False),
    ],
)
def test_azure_match_hosts(host, expected):
    assert AzureDevOpsProvider().match(host) is expected


@pytest.mark.parametrize(
    "git_url",
    [
        PUBLIC_URL,
        "https://org.visualstudio.com/My%20Project/_git/repo",
        "https://org.visualstudio.com/DefaultCollection/My%20Project/_git/repo",
    ],
)
def test_azure_visibility_public_project(git_url):
    body = {"project": {"visibility": "public"}}
    with patch("httpx.get", return_value=_Response(payload=body)) as get:
        assert get_visibility(git_url) == "public"
    assert get.call_args.args[0] == (
        "https://dev.azure.com/org/My%20Project/_apis/git/repositories/repo?api-version=7.1"
    )
    assert "Authorization" not in get.call_args.kwargs["headers"]


def test_azure_visibility_private_with_token():
    body = {"project": {"visibility": "private"}}
    with patch("httpx.get", return_value=_Response(payload=body)) as get:
        assert get_visibility(PUBLIC_URL, PAT) == "private"
    assert get.call_args.kwargs["headers"]["Authorization"].startswith("Basic ")


def test_azure_visibility_sign_in_page_is_no_answer_or_a_rejected_token():
    with patch("httpx.get", return_value=_Response(203)):
        with pytest.raises(ProviderError) as anonymous:
            get_visibility(PUBLIC_URL)
        with pytest.raises(VisibilityError, match="rejected"):
            get_visibility(PUBLIC_URL, PAT)
    assert not isinstance(anonymous.value, VisibilityError)


def test_azure_url_that_names_no_repository_is_refused():
    with pytest.raises(VisibilityError, match="does not look like"):
        get_visibility("https://dev.azure.com/org/project")


def test_azure_validate_token_returns_the_account():
    with patch("httpx.get", side_effect=_azure_get([])):
        assert AzureDevOpsProvider().validate_token(PAT) == {"username": "dev@example.com"}


@pytest.mark.parametrize("status", [203, 401, 403])
def test_azure_rejected_token_is_token_invalid(status):
    with patch("httpx.get", return_value=_Response(status)):
        with pytest.raises(TokenInvalid):
            AzureDevOpsProvider().validate_token(PAT)


def test_azure_listing_maps_levels():
    names = ["reader", "maintainer", "owner"]
    repositories = [_repository(name, repo_id=name) for name in names]
    granted = {("maintainer", 2048), ("owner", 8192)}

    def post(url, **kwargs):
        assert url == "https://dev.azure.com/Org/_apis/security/permissionevaluationbatch"
        return _Response(
            payload={
                "evaluations": [
                    {
                        **evaluation,
                        "value": (evaluation["token"].split("/")[-1], evaluation["permissions"])
                        in granted,
                    }
                    for evaluation in kwargs["json"]["evaluations"]
                ]
            }
        )

    with patch("httpx.get", side_effect=_azure_get(repositories)), patch("httpx.post", post):
        listed = list_accessible_repos("azure_devops", PAT, "org.visualstudio.com")

    levels = {
        name: _map_level("azure_devops", listed[f"dev.azure.com/org/my%20project/_git/{name}"])
        for name in names
    }
    assert levels == {"reader": ladder.READ, "maintainer": ladder.MAINTAIN, "owner": ladder.ADMIN}


@pytest.mark.parametrize("failure", [_Response(403), _Response(500), _Response(429)])
def test_azure_failed_permission_evaluation_leaves_read(failure):
    with (
        patch("httpx.get", side_effect=_azure_get([_repository("repo")])),
        patch("httpx.post", return_value=failure),
    ):
        listed = list_accessible_repos("azure_devops", PAT)
    assert set(map(str, listed.values())) == {
        str({"read": True, "maintain": False, "admin": False})
    }


def test_azure_evaluation_with_a_rejected_token_is_token_invalid():
    with (
        patch("httpx.get", side_effect=_azure_get([_repository("repo")])),
        patch("httpx.post", return_value=_Response(401)),
    ):
        with pytest.raises(TokenInvalid):
            list_accessible_repos("azure_devops", PAT)


@pytest.mark.parametrize(
    "git_url",
    [
        "https://dev.azure.com/Org/My%20Project/_git/Repo",
        "https://org@dev.azure.com/org/My%20Project/_git/repo",
        "https://org.visualstudio.com/My%20Project/_git/repo",
        "https://org.visualstudio.com/DefaultCollection/My%20Project/_git/repo",
    ],
)
def test_visualstudio_and_dev_azure_keys_both_listed(git_url):
    with (
        patch("httpx.get", side_effect=_azure_get([_repository("Repo")])),
        patch("httpx.post", return_value=_Response(payload={"evaluations": []})),
    ):
        listed = list_accessible_repos("azure_devops", PAT)
    assert get_provider(git_url) == "azure_devops"
    assert repo_key(git_url) in listed


@pytest.mark.parametrize(
    "permission,expected",
    [
        ({"read": True, "maintain": False, "admin": False}, ladder.READ),
        ({"read": True, "maintain": True, "admin": False}, ladder.MAINTAIN),
        ({"read": True, "maintain": True, "admin": True}, ladder.ADMIN),
        ({}, ladder.NONE),
        (None, ladder.NONE),
    ],
)
def test_azure_devops_level_mapping(permission, expected):
    assert ladder.azure_devops_level(permission) == expected


@pytest.mark.parametrize(
    "saved_host,git_url,expected",
    [
        (None, PUBLIC_URL, True),
        (None, "https://org.visualstudio.com/p/_git/r", True),
        ("dev.azure.com", "https://org.visualstudio.com/p/_git/r", True),
        (None, "https://app.vssps.visualstudio.com/p/_git/r", False),
        (None, "https://github.com/org/repo", False),
    ],
)
def test_saved_azure_token_is_sent_only_to_azure_hosts(saved_host, git_url, expected):
    assert saved_token_matches_repo("azure_devops", saved_host, git_url) is expected


def test_azure_server_host_setting_stops_startup(monkeypatch):
    set_env_and_reload_config(
        monkeypatch, "CODEKB_AZURE_DEVOPS_CUSTOM_HOST", "https://tfs.example.com"
    )
    with pytest.raises(ConfigurationError, match="Azure DevOps Server is not supported"):
        validate_provider_config()


def test_azure_host_refused_when_not_allowed(monkeypatch):
    set_env_and_reload_config(monkeypatch, "CODEKB_ALLOWED_GIT_HOSTS", "github.com")
    with pytest.raises(codekb_service.ServiceError, match="not in the allowed Git hosts"):
        codekb_service.validate_git_url(PUBLIC_URL)


def test_visualstudio_subdomain_allowed_by_suffix(monkeypatch):
    set_env_and_reload_config(monkeypatch, "CODEKB_ALLOWED_GIT_HOSTS", "visualstudio.com")
    monkeypatch.setattr(
        "src.service.outbound_address_policy._resolve_host_addresses", lambda hostname: []
    )
    url = "https://org.visualstudio.com/p/_git/r"
    assert codekb_service.validate_git_url(url) == url


@pytest.mark.parametrize(
    "outcome",
    [
        "new-sha",
        GitCommandError("git clone", 128, "fatal: unable to access"),
        subprocess.TimeoutExpired(["git", "clone", PUBLIC_URL], 300),
    ],
    ids=["done", "failed", "timeout"],
)
def test_azure_pat_not_in_logs_or_argv(tmp_path, monkeypatch, caplog, outcome):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr("src.service.codekb_service.validate_git_url", lambda url: url)
    header = AzureDevOpsProvider().git_auth_header(PAT)
    orchestrator = RefreshOrchestrator(
        space_id="space",
        prior_status={"git_url": PUBLIC_URL, "git_commit_hash": "old"},
        kb_manager=MagicMock(),
        vectors_client=MagicMock(),
        codekb_service=MagicMock(),
        git_ops=MagicMock(),
    )
    orchestrator.codekb_service.source_provider.work_path.return_value = tmp_path / "clone"
    if isinstance(outcome, str):
        orchestrator.git_ops.clone_shallow.return_value = outcome
    else:
        orchestrator.git_ops.clone_shallow.side_effect = outcome

    try:
        orchestrator._step_clone()
    except RefreshFailed as failure:
        assert PAT not in str(failure)

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert PAT not in logged
    assert header.split()[-1] not in logged
    assert PAT not in str(orchestrator.git_ops.clone_shallow.call_args.args)


isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)


def test_public_azure_space_created_and_analysed(git_remote, service, monkeypatch):
    set_env_and_reload_config(monkeypatch, "CODEKB_ALLOWED_GIT_HOSTS", "dev.azure.com")
    monkeypatch.setattr(support, "GIT_URL", PUBLIC_URL)
    monkeypatch.setattr(support, "GIT_HOST", "dev.azure.com")
    body = {"project": {"visibility": "public"}}

    with patch("httpx.get", return_value=_Response(payload=body)):
        visibility = codekb_service.lookup_repo_visibility(PUBLIC_URL, None)
        started = service.start_analysis(PUBLIC_URL, branch="main", visibility=visibility)
        status = support.wait_for_terminal_status(service, started["space_id"])

    assert visibility == "public"
    assert status["status"] == "READY"
    assert status["component_count"] > 0
