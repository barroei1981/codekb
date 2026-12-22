"""Identity from a signed JWT that the deployment's own proxy puts in a header.

Used only when ``authn.mode`` is ``proxy_jwt``. The token is verified against a
configured key set, issuer and audience and becomes the same ``UserIdentity`` a
Cognito token yields, so every per-space and per-hyperspace decision applies
unchanged. A missing or invalid token yields no identity (fail closed). Logs name
the rejection reason only, never the token or its claims.
"""

import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import jwt as pyjwt
from fastapi import Request

from ..core.config import get_config
from ..core.logging_utils import ConfigurationError

logger = logging.getLogger("codekb.api.proxy_identity")

# The plain-text identity header of local dev (auth.py); it must never carry a signed identity.
LOCAL_DEV_IDENTITY_HEADER = "x-user-identity"

# Asymmetric algorithms only: "none" and the HS* family are never accepted.
ALLOWED_ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"}
)

# Seconds of clock difference tolerated between the proxy and this service.
CLOCK_LEEWAY_SECONDS = 30

JWKS_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class ProxyIdentitySettings:
    header: str
    jwks_url: str
    issuer: str
    audience: str
    subject_claim: str
    email_claim: str
    groups_claim: str
    algorithms: tuple[str, ...]


def _text_setting(key: str) -> str:
    return str(get_config(key, "") or "").strip()


def _algorithm_setting() -> tuple[str, ...]:
    configured = get_config("authn.proxy.algorithms", [])
    names = configured.split(",") if isinstance(configured, str) else configured or []
    return tuple(str(name).strip() for name in names if str(name).strip())


def load_proxy_settings() -> ProxyIdentitySettings:
    """Read and check the ``authn.proxy.*`` settings.

    Raises:
        ConfigurationError: naming every missing or invalid setting, never a value.
    """
    settings = ProxyIdentitySettings(
        header=_text_setting("authn.proxy.header"),
        jwks_url=_text_setting("authn.proxy.jwks_url"),
        issuer=_text_setting("authn.proxy.issuer"),
        audience=_text_setting("authn.proxy.audience"),
        subject_claim=_text_setting("authn.proxy.subject_claim"),
        email_claim=_text_setting("authn.proxy.email_claim"),
        groups_claim=_text_setting("authn.proxy.groups_claim"),
        algorithms=_algorithm_setting(),
    )
    problems: list[str] = []
    for key, value in (
        ("header", settings.header),
        ("jwks_url", settings.jwks_url),
        ("issuer", settings.issuer),
        ("audience", settings.audience),
        ("subject_claim", settings.subject_claim),
        ("email_claim", settings.email_claim),
        ("groups_claim", settings.groups_claim),
    ):
        if not value:
            problems.append(f"authn.proxy.{key} is not set")
    if settings.header.lower() == LOCAL_DEV_IDENTITY_HEADER:
        problems.append("authn.proxy.header must not be the local-dev identity header")
    if settings.jwks_url:
        parsed = urlparse(settings.jwks_url)
        if parsed.scheme != "https" or not parsed.hostname:
            problems.append("authn.proxy.jwks_url must be an https URL")
    if not settings.algorithms:
        problems.append("authn.proxy.algorithms is empty")
    elif not set(settings.algorithms) <= ALLOWED_ALGORITHMS:
        problems.append("authn.proxy.algorithms lists an algorithm that is not allowed")
    if problems:
        raise ConfigurationError("authn.mode=proxy_jwt cannot start: " + "; ".join(problems))
    return settings


def _verified_group_names(claims: dict[str, Any], groups_claim: str) -> tuple[str, ...]:
    groups = claims.get(groups_claim)
    if isinstance(groups, list) and all(isinstance(name, str) for name in groups):
        return tuple(groups)
    return ()


class ProxyIdentityVerifier:
    """Verifies the proxy's identity header and maps it to a ``UserIdentity``."""

    def __init__(self, settings: ProxyIdentitySettings, jwks_client: Any | None = None) -> None:
        self._settings = settings
        self._jwks_client = jwks_client or pyjwt.PyJWKClient(
            settings.jwks_url, cache_keys=True, timeout=JWKS_TIMEOUT_SECONDS
        )

    def identity_from_request(self, request: Request) -> Any | None:
        """The verified identity, or None when the header is missing or fails verification."""
        token = request.headers.get(self._settings.header, "").strip()
        if not token:
            return self._reject("missing_header")
        claims = self._verified_claims(token)
        if claims is None:
            return None
        return self._identity_from_claims(claims)

    def _verified_claims(self, token: str) -> dict[str, Any] | None:
        from .auth import _signing_key_with_refresh

        try:
            algorithm = pyjwt.get_unverified_header(token).get("alg")
        except pyjwt.InvalidTokenError:
            self._reject("invalid_token")
            return None
        if algorithm not in self._settings.algorithms:
            self._reject("bad_algorithm")
            return None
        signing_key = _signing_key_with_refresh(self._jwks_client, token)
        if signing_key is None:
            self._reject("unknown_key")
            return None
        try:
            return pyjwt.decode(
                token,
                signing_key.key,
                algorithms=[algorithm],
                issuer=self._settings.issuer,
                audience=self._settings.audience,
                leeway=CLOCK_LEEWAY_SECONDS,
                options={"require": ["exp", "iss", "aud"]},
            )
        except pyjwt.ExpiredSignatureError:
            self._reject("expired")
        except pyjwt.InvalidIssuerError:
            self._reject("wrong_issuer")
        except pyjwt.InvalidAudienceError:
            self._reject("wrong_audience")
        except pyjwt.InvalidSignatureError:
            self._reject("bad_signature")
        except pyjwt.MissingRequiredClaimError as missing:
            self._reject(_reason_for_missing_claim(missing.claim))
        except (pyjwt.InvalidTokenError, ValueError, TypeError):
            self._reject("invalid_token")
        return None

    def _identity_from_claims(self, claims: dict[str, Any]) -> Any | None:
        from .auth import UserIdentity

        subject = claims.get(self._settings.subject_claim)
        if not isinstance(subject, str) or not subject.strip():
            return self._reject("missing_subject")
        email = claims.get(self._settings.email_claim)
        return UserIdentity(
            email=email if isinstance(email, str) and email.strip() else subject,
            sub=subject,
            groups=_verified_group_names(claims, self._settings.groups_claim),
        )

    @staticmethod
    def _reject(reason: str) -> None:
        logger.warning("proxy_identity.rejected reason=%s", reason)
        return None


def _reason_for_missing_claim(claim: str) -> str:
    return {"iss": "wrong_issuer", "aud": "wrong_audience", "exp": "expired"}.get(
        claim, "invalid_token"
    )
