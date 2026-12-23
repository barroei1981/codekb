"""KMS envelope encryption of one short secret.

  data key   - 256-bit, fresh per seal, from KMS GenerateDataKey
  content    - AES-256-GCM(plaintext) under a random 96-bit nonce, 128-bit tag
  wrapping   - the data key sealed by a KMS key
  binding    - the KMS encryption context, also used as AES-GCM additional data

The plaintext data key is never returned. Unsealing needs the same context as sealing, so KMS
refuses to open a value for a caller that cannot rebuild it.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any

import boto3
from botocore.exceptions import ClientError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..core.config import get_config

SEALED_FIELDS = ("wrapped_key", "nonce", "ciphertext")
_NONCE_BYTES = 12


class EnvelopeError(Exception):
    """The sealed value could not be opened: KMS refused, or the content failed authentication."""


def kms_client() -> Any:
    region = get_config("storage.s3.region") or None
    return boto3.client("kms", region_name=region) if region else boto3.client("kms")


def canonical_aad(context: dict[str, str]) -> bytes:
    """Serialize the encryption context byte-identically for AAD.

    Sorted keys + fixed separators: seal and unseal must produce the exact same bytes or GCM
    verification fails.
    """
    return json.dumps(context, sort_keys=True, separators=(",", ":")).encode()


def seal(kms: Any, key_arn: str, plaintext: str, context: dict[str, str]) -> dict[str, str]:
    data_key = kms.generate_data_key(KeyId=key_arn, KeySpec="AES_256", EncryptionContext=context)
    nonce = os.urandom(_NONCE_BYTES)
    ciphertext = AESGCM(data_key["Plaintext"]).encrypt(
        nonce, plaintext.encode(), canonical_aad(context)
    )
    return {
        "wrapped_key": base64.b64encode(data_key["CiphertextBlob"]).decode(),
        "nonce": base64.b64encode(nonce).decode(),
        "ciphertext": base64.b64encode(ciphertext).decode(),
    }


def unseal(kms: Any, key_arn: str, entry: dict[str, str], context: dict[str, str]) -> str:
    try:
        data_key = kms.decrypt(
            CiphertextBlob=base64.b64decode(entry["wrapped_key"]),
            EncryptionContext=context,
            KeyId=key_arn,
        )["Plaintext"]
    except ClientError as error:
        # A context or key mismatch is KMS refusing: do not say which check failed.
        raise EnvelopeError("the sealed value could not be decrypted") from error
    try:
        return (
            AESGCM(data_key)
            .decrypt(
                base64.b64decode(entry["nonce"]),
                base64.b64decode(entry["ciphertext"]),
                canonical_aad(context),
            )
            .decode()
        )
    except InvalidTag as error:
        raise EnvelopeError("the sealed value failed authentication") from error
