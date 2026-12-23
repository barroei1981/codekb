"""Push webhooks: the per-space secret, and the receiver that turns a signed push into one refresh."""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cache
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from botocore.exceptions import BotoCoreError, ClientError

from ..core.config import get_config, get_positive_int
from ..gitcreds import envelope
from ..gitcreds.providers import get_provider
from ..persistence.conditional_store import ConditionalStoreError
from .audit_completion import AuditedChange, activated
from .audit_log import AuditActor, current_request_id, safe_text
from .errors import (
    AuditUnavailableError,
    PipelineCapacityError,
    ServiceError,
    SpaceBusyError,
    SpaceLockUnavailableError,
    SpaceNotFoundError,
)
from .webhook_events import parse_push, verify_signature

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = logging.getLogger(__name__)

SUPPORTED_PROVIDERS = ("github", "gitlab", "bitbucket")
SECRET_PURPOSE = "codekb-webhook-secret"
AUDIT_ACTION = "space.webhook.refresh"
_MAX_START_ATTEMPTS = 3
_SEALED_FIELDS = frozenset(envelope.SEALED_FIELDS)


def space_provider(status: dict[str, Any]) -> str | None:
    """The Git provider recorded for the space, worked out from its URL for an older space."""
    return status.get("provider") or (
        get_provider(status["git_url"]) if status.get("git_url") else None
    )


class WebhookUnavailableError(ServiceError):
    """The webhook secret could not be sealed or opened: the key service or the store failed."""

    def __init__(self) -> None:
        super().__init__("Webhook secret storage is unavailable; try again later.", status_code=503)


class WebhookSecretStore:
    """Creates webhook secrets and opens them again, keeping an opened secret briefly in memory."""

    def __init__(
        self,
        kms_factory: Callable[[], Any],
        key_arn: Callable[[], str],
        *,
        cache_seconds: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._kms_factory = kms_factory
        self._key_arn = key_arn
        self._cache_seconds = cache_seconds
        self._clock = clock
        self._kms: Any = None
        self._guard = threading.Lock()
        self._opened: dict[tuple[str, str], tuple[str, float]] = {}

    @staticmethod
    def _context(space_id: str, provider: str) -> dict[str, str]:
        return {"space_id": space_id, "provider": provider, "purpose": SECRET_PURPOSE}

    @property
    def _kms_client(self) -> Any:
        if self._kms is None:
            self._kms = self._kms_factory()
        return self._kms

    def create(self, space_id: str, provider: str) -> tuple[str, dict[str, str]]:
        """A new secret and its sealed envelope. The plaintext exists only in the return value."""
        new_secret = secrets.token_urlsafe(32)
        sealed = self._guarded(
            lambda: envelope.seal(
                self._kms_client,
                self._key_arn(),
                new_secret,
                self._context(space_id, provider),
            )
        )
        return new_secret, sealed

    def secret_for(self, space_id: str, provider: str, sealed: dict[str, str]) -> str:
        """The plaintext secret of an envelope; opened once per cache period."""
        cache_key = (space_id, sealed["ciphertext"])
        now = self._clock()
        with self._guard:
            cached = self._opened.get(cache_key)
        if cached is not None and cached[1] > now:
            return cached[0]
        opened = self._guarded(
            lambda: envelope.unseal(
                self._kms_client, self._key_arn(), sealed, self._context(space_id, provider)
            )
        )
        with self._guard:
            self._opened = {key: kept for key, kept in self._opened.items() if kept[1] > now}
            self._opened[cache_key] = (opened, now + self._cache_seconds)
        return opened

    @staticmethod
    def _guarded(operation: Callable[[], Any]) -> Any:
        try:
            return operation()
        except (envelope.EnvelopeError, ClientError, BotoCoreError) as error:
            logger.error("webhook.secret_unavailable error=%s", type(error).__name__)
            raise WebhookUnavailableError() from error


@dataclass(frozen=True)
class WebhookResult:
    status_code: int
    body: dict[str, str]


_REJECTED = WebhookResult(401, {"detail": "Signature verification failed."})
_UNAVAILABLE = WebhookResult(503, {"detail": "Webhooks are unavailable; retry later."})


@dataclass(frozen=True)
class RotatedWebhook:
    provider: str
    secret: str
    created_at: str


class WebhookService:
    """Rotates a space's webhook secret and answers the push deliveries signed with it."""

    def __init__(self, facade: "CodeKBService", secret_store: WebhookSecretStore) -> None:
        self._facade = facade
        self._secrets = secret_store

    @classmethod
    def from_config(cls, facade: "CodeKBService") -> WebhookService:
        store = WebhookSecretStore(
            envelope.kms_client,
            lambda: (get_config("gitcreds.kms_key_arn", "") or "").strip(),
            cache_seconds=get_positive_int("webhooks.secret_cache_seconds"),
        )
        return cls(facade, store)

    def rotate(self, space_id: str, created_by: str) -> RotatedWebhook:
        """Replace the space's webhook secret. The new secret is returned here and nowhere else.

        Raises SpaceNotFoundError, ServiceError (400, 409 or 503) or SpaceBusyError.
        """
        status = self._facade._read_status(space_id)
        if status is None:
            raise SpaceNotFoundError(space_id)
        provider = space_provider(status)
        if provider not in SUPPORTED_PROVIDERS:
            raise ServiceError(
                "Webhooks need a Git-sourced space on GitHub, GitLab or Bitbucket.",
                status_code=400,
            )
        if not (get_config("gitcreds.kms_key_arn", "") or "").strip():
            raise ServiceError(
                "Webhooks need CODEKB_GIT_CREDENTIALS_KMS_KEY_ARN to be set.", status_code=400
            )
        new_secret, sealed = self._secrets.create(space_id, provider)
        created_at = datetime.now(timezone.utc).isoformat()
        record = {
            "provider": provider,
            "secret_envelope": sealed,
            "created_at": created_at,
            "created_by": created_by,
        }
        with self._facade.space_lock.hold(space_id, "settings"):
            self._facade.status_store.change_status(
                space_id, lambda current: {**current, "webhook": record}
            )
        logger.info("webhook.rotated space=%s provider=%s", space_id, provider)
        return RotatedWebhook(provider, new_secret, created_at)

    def handle(
        self, provider: str, space_id: str, headers: Mapping[str, str], raw_body: bytes
    ) -> WebhookResult:
        """Answer one delivery. Nothing is parsed or started before the signature has been verified."""
        try:
            status = self._facade.status_store.read_status_strictly(space_id)
            hook = (status or {}).get("webhook")
            if not _is_usable(hook) or hook["provider"] != provider:
                logger.warning("webhook.rejected provider=%s reason=no_webhook", provider)
                return _REJECTED
            secret = self._secrets.secret_for(space_id, provider, hook["secret_envelope"])
        except WebhookUnavailableError:
            return _UNAVAILABLE
        except Exception:
            logger.error("webhook.status_unreadable provider=%s", provider, exc_info=True)
            return _UNAVAILABLE
        if not verify_signature(provider, headers, raw_body, secret):
            logger.warning(
                "webhook.rejected provider=%s space=%s reason=bad_signature", provider, space_id
            )
            self._facade.audit.record_completion(
                _actor(provider),
                AUDIT_ACTION,
                "space",
                space_id,
                "denied",
                {"reason": "bad_signature"},
                request_id=current_request_id(),
            )
            return _REJECTED
        return self._accept(provider, space_id, status, headers, raw_body)

    def _accept(
        self,
        provider: str,
        space_id: str,
        status: dict[str, Any],
        headers: Mapping[str, str],
        raw_body: bytes,
    ) -> WebhookResult:
        try:
            payload = json.loads(raw_body)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            return WebhookResult(400, {"detail": "The payload is not a JSON object."})
        event = parse_push(provider, headers, payload)
        if not event.is_push:
            return self._answered(provider, space_id, "ignored", None, reason="event")
        tracked_branch = status.get("branch") or event.default_branch
        if tracked_branch not in event.branches:
            return self._answered(provider, space_id, "ignored", tracked_branch, reason="branch")
        try:
            outcome = self._start_refresh(provider, space_id, status, {"branch": tracked_branch})
        except AuditUnavailableError:
            return _UNAVAILABLE
        except PipelineCapacityError:
            return WebhookResult(503, {"detail": "Refresh capacity is full; retry later."})
        except (SpaceLockUnavailableError, ConditionalStoreError):
            return _UNAVAILABLE
        except ServiceError as error:
            logger.warning(
                "webhook.not_started space=%s reason=%s", space_id, safe_text(str(error))
            )
            return self._answered(provider, space_id, "ignored", tracked_branch, reason="not_ready")
        return self._answered(provider, space_id, outcome, tracked_branch)

    def start_follow_up(self, space_id: str) -> None:
        """Start the one refresh a push asked for while the space was busy; never raises.

        When it cannot start the request is dropped: the next push starts a refresh again.
        """
        try:
            status = self._facade.status_store.read_status_strictly(space_id)
            if status is None:
                logger.info("webhook.follow_up_skipped space=%s reason=space_gone", space_id)
                return
            provider = (status.get("webhook") or {}).get("provider", "unknown")
            outcome = self._start_refresh(provider, space_id, status, {"follow_up": True})
        except Exception as error:
            logger.warning(
                "webhook.follow_up_dropped space=%s reason=%s", space_id, type(error).__name__
            )
            return
        logger.info("webhook.follow_up space=%s result=%s", space_id, outcome)

    def _start_refresh(
        self, provider: str, space_id: str, status: dict[str, Any], detail: dict[str, Any]
    ) -> str:
        """``started`` when a refresh began, ``queued`` when the space is busy and will run one after."""
        lock = self._facade.space_lock
        change = AuditedChange(
            self._facade.audit,
            _actor(provider),
            AUDIT_ACTION,
            "space",
            space_id,
            current_request_id(),
            lambda kind, target: self._facade.read_status(target),
        )
        change.start({"provider": provider, **detail})
        with activated(change):
            try:
                for _ in range(_MAX_START_ATTEMPTS):
                    try:
                        self._facade.refresh_space(
                            space_id, actor="webhook", actor_sub=status.get("created_by_sub")
                        )
                        return "started"
                    except SpaceBusyError:
                        if lock.request_follow_up(space_id):
                            change.finish("succeeded", {"queued": True})
                            return "queued"
                raise SpaceLockUnavailableError()
            except Exception as error:
                if not change.claimed_by_job:
                    change.finish("failed", {"error": safe_text(str(error))})
                raise

    @staticmethod
    def _answered(
        provider: str, space_id: str, result: str, branch: str | None, *, reason: str | None = None
    ) -> WebhookResult:
        logger.info(
            "webhook.accepted provider=%s space=%s result=%s branch=%s",
            provider,
            space_id,
            result,
            branch,
        )
        return WebhookResult(202, {"result": result, **({"reason": reason} if reason else {})})


def _actor(provider: str) -> AuditActor:
    return AuditActor(subject=f"webhook:{provider}", auth_mode="webhook_signature")


def _is_usable(hook: Any) -> bool:
    return (
        isinstance(hook, dict)
        and isinstance(hook.get("provider"), str)
        and isinstance(hook.get("secret_envelope"), dict)
        and _SEALED_FIELDS <= hook["secret_envelope"].keys()
    )


@cache
def webhooks_of(facade: "CodeKBService") -> WebhookService:
    """The one webhook service of a service instance."""
    return WebhookService.from_config(facade)
