"""The KMS envelope shared by the git credential store and the webhook secret store."""

import base64
import json

import pytest

from src.gitcreds import envelope
from test.test_git_credentials import FakeKMS

KEY_ARN = FakeKMS().key_arn
CONTEXT = {"space_id": "demo", "provider": "github", "purpose": "unit-test"}


def test_round_trip_returns_the_plaintext():
    kms = FakeKMS()

    sealed = envelope.seal(kms, KEY_ARN, "s3cr3t", CONTEXT)

    assert envelope.unseal(kms, KEY_ARN, sealed, CONTEXT) == "s3cr3t"


def test_sealed_entry_holds_only_the_three_base64_fields():
    sealed = envelope.seal(FakeKMS(), KEY_ARN, "s3cr3t", CONTEXT)

    assert set(sealed) == {"wrapped_key", "nonce", "ciphertext"}
    assert all(base64.b64decode(value) for value in sealed.values())
    assert "s3cr3t" not in json.dumps(sealed)


def test_each_seal_uses_a_fresh_nonce_and_data_key():
    kms = FakeKMS()

    first = envelope.seal(kms, KEY_ARN, "same", CONTEXT)
    second = envelope.seal(kms, KEY_ARN, "same", CONTEXT)

    assert first["nonce"] != second["nonce"]
    assert first["wrapped_key"] != second["wrapped_key"]


def test_another_context_is_refused_by_kms():
    kms = FakeKMS()
    sealed = envelope.seal(kms, KEY_ARN, "s3cr3t", CONTEXT)

    with pytest.raises(envelope.EnvelopeError):
        envelope.unseal(kms, KEY_ARN, sealed, {**CONTEXT, "space_id": "other"})


def test_tampered_ciphertext_fails_authentication():
    kms = FakeKMS()
    sealed = envelope.seal(kms, KEY_ARN, "s3cr3t", CONTEXT)
    flipped = bytearray(base64.b64decode(sealed["ciphertext"]))
    flipped[0] ^= 1

    with pytest.raises(envelope.EnvelopeError):
        envelope.unseal(
            kms,
            KEY_ARN,
            {**sealed, "ciphertext": base64.b64encode(bytes(flipped)).decode()},
            CONTEXT,
        )


def test_context_key_order_does_not_matter():
    kms = FakeKMS()
    sealed = envelope.seal(kms, KEY_ARN, "s3cr3t", CONTEXT)

    assert envelope.unseal(kms, KEY_ARN, sealed, dict(reversed(list(CONTEXT.items())))) == "s3cr3t"
