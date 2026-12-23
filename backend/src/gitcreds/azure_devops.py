"""Azure DevOps Services (cloud). Azure DevOps Server is not supported.

A repository has two clone URL families, so the listing emits one permission key per form:
``dev.azure.com/{org}/{project}/_git/{repo}`` and
``{org}.visualstudio.com[/DefaultCollection]/{project}/_git/{repo}``. Keys carry names
percent-encoded, as the clone URLs do.
"""

from __future__ import annotations

from typing import Any, Iterator, Optional
from urllib.parse import quote, unquote

import httpx

from ..core.logging_utils import get_logger
from .provider_http import (
    _MAX_PROVIDER_REPO_PAGES,
    ProviderError,
    TokenInvalid,
    _basic_auth_header,
    _http_timeout,
    _identity,
    _list_get,
)

logger = get_logger(__name__)

AZURE_DEVOPS = "azure_devops"

_API_BASE = "https://dev.azure.com"
_ACCOUNTS_BASE = "https://app.vssps.visualstudio.com"
_ACCOUNTS_HOST = "app.vssps.visualstudio.com"
_API_VERSION = "7.1"

# The "Git Repositories" security namespace and the bits that decide the three levels.
_GIT_NAMESPACE_ID = "2e9eb7ed-3c0a-47d4-87c1-0ffdd275fd87"
_PERMISSION_BITS = {"read": 2, "maintain": 2048, "admin": 8192}
_REPOS_PER_EVALUATION_BATCH = 100

# Characters a browser leaves unencoded in a path segment of a clone URL.
_URL_SEGMENT_SAFE = "()!$&'*+,;=@:"


def _segment(name: str) -> str:
    return quote(name, safe=_URL_SEGMENT_SAFE)


def _json_body(response: httpx.Response) -> dict[str, Any]:
    # Azure DevOps answers a bad token with 203 and an HTML sign-in page.
    if response.status_code == 203:
        raise TokenInvalid("Invalid or expired token")
    try:
        body = response.json()
    except ValueError as error:
        raise ProviderError("Azure DevOps returned a non-JSON response") from error
    if not isinstance(body, dict):
        raise ProviderError("Azure DevOps returned an unexpected response")
    return body


class AzureDevOpsProvider:
    """dev.azure.com and {org}.visualstudio.com, with a personal access token."""

    id = AZURE_DEVOPS
    _HOST = "dev.azure.com"
    _CLOUD_SUFFIX = ".visualstudio.com"
    _SELF_HOSTED_KEY = "gitcreds.azure_devops_custom_host"

    def match(self, host: str) -> bool:
        host = host.strip().lower()
        return host == self._HOST or (
            host.endswith(self._CLOUD_SUFFIX) and host != _ACCOUNTS_HOST
        )

    def git_auth_header(self, token: str) -> str:
        # Azure DevOps ignores the user name of a personal access token.
        return _basic_auth_header("pat", token)

    def validate_token(self, token: str, host: Optional[str] = None) -> dict:
        profile = self._profile(token)
        return {"username": _identity(profile, "Azure DevOps", "emailAddress", "displayName")}

    def visibility_request(
        self, segments: list[str], is_cloud: bool, base: str, token: Optional[str]
    ) -> Optional[tuple[str, dict]]:
        parts = [unquote(part) for part in segments]
        host = base.removeprefix("https://")
        if host == self._HOST:
            organisation, parts = (parts[0], parts[1:]) if parts else ("", [])
        else:
            organisation = host.removesuffix(self._CLOUD_SUFFIX)
            if parts and parts[0].lower() == "defaultcollection":
                parts = parts[1:]
        if not organisation or len(parts) != 3 or parts[1] != "_git":
            return None
        url = (
            f"{_API_BASE}/{_segment(organisation)}/{_segment(parts[0])}/_apis/git/repositories/"
            f"{_segment(parts[2])}?api-version={_API_VERSION}"
        )
        headers = {"Accept": "application/json"}
        if token:
            name, _, value = self.git_auth_header(token).partition(": ")
            headers[name] = value
        return url, headers

    def reads_public(self, body: dict, is_cloud: bool) -> bool:
        return (body.get("project") or {}).get("visibility") == "public"

    def list_accessible_repos(self, token: str, host: Optional[str] = None) -> dict[str, Any]:
        member_id = _identity(self._profile(token), "Azure DevOps", "id")
        accounts = _json_body(
            _list_get(
                f"{_ACCOUNTS_BASE}/_apis/accounts",
                self._headers(token),
                {"memberId": member_id, "api-version": _API_VERSION},
                "Azure DevOps",
            )
        )
        repos: dict[str, Any] = {}
        for account in accounts.get("value") or []:
            organisation = (account or {}).get("accountName")
            if organisation:
                repos.update(self._organisation_repos(token, organisation))
        return repos

    def _headers(self, token: str) -> dict[str, str]:
        name, _, value = self.git_auth_header(token).partition(": ")
        return {name: value, "Accept": "application/json"}

    def _profile(self, token: str) -> dict[str, Any]:
        try:
            response = httpx.get(
                f"{_ACCOUNTS_BASE}/_apis/profile/profiles/me",
                params={"api-version": _API_VERSION},
                headers=self._headers(token),
                timeout=_http_timeout(),
            )
        except httpx.HTTPError as error:
            raise ProviderError(f"Could not reach Azure DevOps: {error}") from error
        if response.status_code in (401, 403):
            raise TokenInvalid("Invalid or expired token")
        if response.status_code >= 400:
            raise ProviderError(f"Azure DevOps returned {response.status_code}")
        return _json_body(response)

    def _repository_pages(self, token: str, organisation: str) -> Iterator[list[dict]]:
        params: dict[str, str] = {"api-version": _API_VERSION}
        for _ in range(_MAX_PROVIDER_REPO_PAGES):
            response = _list_get(
                f"{_API_BASE}/{_segment(organisation)}/_apis/git/repositories",
                self._headers(token),
                params,
                "Azure DevOps",
            )
            yield _json_body(response).get("value") or []
            continuation = response.headers.get("x-ms-continuationtoken")
            if not continuation:
                return
            params = {**params, "continuationToken": continuation}

    def _organisation_repos(self, token: str, organisation: str) -> dict[str, Any]:
        repos: dict[str, Any] = {}
        for page in self._repository_pages(token, organisation):
            for start in range(0, len(page), _REPOS_PER_EVALUATION_BATCH):
                batch = page[start : start + _REPOS_PER_EVALUATION_BATCH]
                for repository, permission in zip(
                    batch, self._permissions(token, organisation, batch)
                ):
                    for key in self._keys(organisation, repository):
                        repos[key] = permission
        return repos

    def _keys(self, organisation: str, repository: dict) -> list[str]:
        name = repository.get("name")
        project = (repository.get("project") or {}).get("name")
        if not name or not project:
            return []
        path = f"{_segment(project)}/_git/{_segment(name)}"
        visualstudio = f"{organisation}{self._CLOUD_SUFFIX}"
        return [
            key.lower()
            for key in (
                f"{self._HOST}/{_segment(organisation)}/{path}",
                f"{visualstudio}/{path}",
                f"{visualstudio}/DefaultCollection/{path}",
            )
        ]

    def _permissions(
        self, token: str, organisation: str, repositories: list[dict]
    ) -> list[dict[str, bool]]:
        """The levels of each listed repository; READ alone when they cannot be evaluated."""
        repository_tokens = [
            f"repoV2/{(repo.get('project') or {}).get('id')}/{repo.get('id')}"
            for repo in repositories
        ]
        granted: set[tuple[str, int]] = set()
        try:
            granted = self._evaluate(token, organisation, repository_tokens)
        except TokenInvalid:
            raise
        except ProviderError as error:
            logger.warning(
                "Azure DevOps permission evaluation failed for one organisation; "
                "its repositories stay at read: %s",
                error,
            )
        return [
            {
                level: level == "read" or (repository_token, bit) in granted
                for level, bit in _PERMISSION_BITS.items()
            }
            for repository_token in repository_tokens
        ]

    def _evaluate(
        self, token: str, organisation: str, repository_tokens: list[str]
    ) -> set[tuple[str, int]]:
        evaluations = [
            {
                "securityNamespaceId": _GIT_NAMESPACE_ID,
                "token": repository_token,
                "permissions": bit,
            }
            for repository_token in repository_tokens
            for bit in _PERMISSION_BITS.values()
        ]
        try:
            response = httpx.post(
                f"{_API_BASE}/{_segment(organisation)}/_apis/security/permissionevaluationbatch",
                params={"api-version": _API_VERSION},
                headers=self._headers(token),
                json={"alwaysAllowAdministrators": False, "evaluations": evaluations},
                timeout=_http_timeout(),
            )
        except httpx.HTTPError as error:
            raise ProviderError(f"Could not reach Azure DevOps: {error}") from error
        if response.status_code == 401:
            raise TokenInvalid("Invalid or expired token")
        if response.status_code >= 400:
            raise ProviderError(f"Azure DevOps returned {response.status_code}")
        return {
            (evaluation.get("token"), evaluation.get("permissions"))
            for evaluation in _json_body(response).get("evaluations") or []
            if evaluation.get("value") is True
        }
