"""DELETE /api/admin/users/{subject}/chats: the administrator purge of one user's saved chats."""

import json
import logging
from contextlib import contextmanager
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.app import authz_exception_handler
from src.api.routes import admin
from src.authz.errors import AuthzError
from src.persistence.chat_store import ChatStore
from src.persistence.conditional_store import ConditionalStoreError
from src.service.codekb_service import CodeKBService
from test.audit_support import entries_for

LOCAL_DEV_SUBJECT = "local-dev"


@pytest.fixture
def svc() -> CodeKBService:
    return CodeKBService.instance()


@pytest.fixture
def client(svc):
    app = FastAPI()
    app.include_router(admin.router, prefix="/api/admin")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    with patch.object(auth_mod, "_REQUIRE_AUTH", False):
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client


@contextmanager
def administrators(*subjects: str):
    values = {"authz.admin_subjects": list(subjects), "authz.admin_groups": []}
    with patch(
        "src.authz.deployment_permissions.get_config",
        side_effect=lambda key, default=None: values.get(key, default),
    ):
        yield


@pytest.fixture
def admin_user():
    with administrators(LOCAL_DEV_SUBJECT):
        yield


@pytest.fixture
def subject() -> str:
    return f"removed.user+{uuid4().hex}@example.test"


def save_chat(svc: CodeKBService, subject: str) -> str:
    chat_id = uuid4().hex
    svc.chats.store.put(
        subject,
        {
            "schema_version": 1,
            "chat_id": chat_id,
            "owner_subject": subject,
            "title": "a chat",
            "updated_at": "2032-01-01T00:00:00+00:00",
            "history": [],
        },
    )
    return chat_id


def purge(client: TestClient, subject: str):
    return client.delete(f"/api/admin/users/{quote(subject, safe='')}/chats")


def purge_entries(svc: CodeKBService, owner_key: str) -> list[dict]:
    """The allowed entry of this purge and every entry written after it, oldest first.

    The entry for a failure carries only the error, so it is found by following the allowed one.
    """
    entries = entries_for(svc.kb_manager.s3_client, "users")
    starts = [
        index
        for index, entry in enumerate(entries)
        if entry["detail"] and entry["detail"].get("owner_key") == owner_key
    ]
    return entries[starts[0] :] if starts else []


def test_non_admin_403(client, svc, subject):
    chat_id = save_chat(svc, subject)

    with administrators("someone-else"):
        response = purge(client, subject)

    assert response.status_code == 403
    assert response.json()["error"] == "permission_denied"
    assert svc.chats.store.get(subject, chat_id) is not None


def test_nobody_is_an_administrator_by_default(client, subject):
    with administrators():
        assert purge(client, subject).status_code == 403


def test_the_refusal_is_not_hidden_behind_a_validation_error(client):
    with administrators("someone-else"):
        assert client.delete(f"/api/admin/users/{'x' * 300}/chats").status_code == 403


def test_admin_purge_deletes_all_chats_of_subject_only(client, admin_user, svc, subject):
    other_subject = f"other-{uuid4().hex}"
    for _ in range(3):
        save_chat(svc, subject)
    kept_chat_id = save_chat(svc, other_subject)

    response = purge(client, subject)

    assert response.status_code == 200
    assert response.json() == {"deleted": 3}
    assert svc.chats.list_chats(subject) == []
    assert svc.chats.store.get(other_subject, kept_chat_id) is not None


def test_purge_keeps_the_deployment_salt(client, admin_user, svc, subject):
    save_chat(svc, subject)
    owner_key = svc.chats.store.owner_key(subject)

    purge(client, subject)

    assert ChatStore(svc.chats.store._store).owner_key(subject) == owner_key


def test_purge_idempotent(client, admin_user, svc, subject):
    save_chat(svc, subject)

    assert purge(client, subject).json() == {"deleted": 1}
    assert purge(client, subject).json() == {"deleted": 0}


def test_purge_of_a_subject_with_no_chats_is_zero(client, admin_user, subject):
    response = purge(client, subject)

    assert response.status_code == 200
    assert response.json() == {"deleted": 0}


def test_purge_writes_audit_without_purged_subject(client, admin_user, svc, subject):
    save_chat(svc, subject)
    save_chat(svc, subject)
    owner_key = svc.chats.store.owner_key(subject)

    purge(client, subject)

    allowed, succeeded = purge_entries(svc, owner_key)
    assert (allowed["outcome"], allowed["detail"]) == ("allowed", {"owner_key": owner_key})
    assert (succeeded["outcome"], succeeded["detail"]) == (
        "succeeded",
        {"owner_key": owner_key, "deleted": 2},
    )
    for entry in (allowed, succeeded):
        assert entry["action"] == "chats.purge"
        assert entry["object"] == {"type": "settings", "id": "users"}
        assert entry["actor"]["subject"] == LOCAL_DEV_SUBJECT
        assert subject not in json.dumps(entry)


def test_a_refused_purge_writes_no_entry(client, svc, subject):
    owner_key = svc.chats.store.owner_key(subject)

    with administrators("someone-else"):
        purge(client, subject)

    assert purge_entries(svc, owner_key) == []


def test_a_failed_deletion_answers_503_and_records_failed(client, admin_user, svc, subject):
    save_chat(svc, subject)
    owner_key = svc.chats.store.owner_key(subject)

    with patch.object(ChatStore, "delete_all", side_effect=ConditionalStoreError("bucket down")):
        response = purge(client, subject)

    assert response.status_code == 503
    allowed, failed = purge_entries(svc, owner_key)
    assert (allowed["outcome"], failed["outcome"]) == ("allowed", "failed")


def test_no_purge_when_the_allowed_entry_cannot_be_written(client, admin_user, svc, subject):
    chat_id = save_chat(svc, subject)

    with patch(
        "src.service.audit_log.AuditStore.put", side_effect=ConditionalStoreError("bucket down")
    ):
        response = purge(client, subject)

    assert response.status_code == 503
    assert svc.chats.store.get(subject, chat_id) is not None


def test_the_purged_subject_is_not_logged(client, admin_user, svc, subject, caplog):
    save_chat(svc, subject)

    with caplog.at_level(logging.DEBUG):
        purge(client, subject)

    assert subject not in caplog.text


def test_a_subject_over_the_length_limit_is_refused(client, admin_user):
    response = client.delete(f"/api/admin/users/{'x' * 257}/chats")

    assert response.status_code == 422


@pytest.mark.parametrize("path_subject", ["a%2Fb", "a/b", ""])
def test_a_subject_with_a_slash_or_none_matches_no_route(client, admin_user, path_subject):
    assert client.delete(f"/api/admin/users/{path_subject}/chats").status_code == 404


def test_a_subject_of_the_longest_allowed_length_is_accepted(client, admin_user):
    assert client.delete(f"/api/admin/users/{'x' * 256}/chats").json() == {"deleted": 0}
