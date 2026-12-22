"""Push webhooks: the per-space secret, kept sealed in the space's status.json."""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections.abc import Callable
from functools import cache
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from botocore.exceptions import BotoCoreError, ClientError

from ..core.config import get_config, get_positive_int
from ..gitcreds import envelope
from ..gitcreds.providers import get_provider
from .errors import ServiceError, SpaceNotFoundError

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = logging.getLogger(__name__)

SUPPORTED_PROVIDERS = ("github", "gitlab", "bitbucket")
SECRET_PURPOSE = "codekb-webhook-secret"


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
class RotatedWebhook:
    provider: str
    secret: str
    created_at: str


class WebhookService:
    """Creates and rotates a space's webhook secret."""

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


@cache
def webhooks_of(facade: "CodeKBService") -> WebhookService:
    """The one webhook service of a service instance."""
    return WebhookService.from_config(facade)
