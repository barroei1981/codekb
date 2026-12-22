"""JSON objects in the KB bucket claimed and changed with S3 conditional writes.

Cross-replica coordination (space lock, leases) rests on two S3 guarantees: a create
with ``If-None-Match: *`` succeeds for exactly one writer, and a write or delete with
``If-Match`` succeeds only while the object still has the ETag the caller read.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

logger = logging.getLogger(__name__)

# S3 answers 412 when the precondition fails and 409 when conditional writes to the same
# key collide in flight; both mean "another writer won".
_LOST_RACE_CODES = frozenset({"PreconditionFailed", "ConditionalRequestConflict"})
_MISSING_KEY_CODES = frozenset({"NoSuchKey", "404"})
_LIST_PAGE_SIZE = 1000


class ConditionalStoreError(Exception):
    """An S3 call failed for a reason other than a lost race or a missing key."""


def _error_code(error: ClientError) -> str:
    return str(error.response.get("Error", {}).get("Code", ""))


class ConditionalObjectStore:
    """Create, read, replace and delete JSON objects in one bucket with ETag preconditions."""

    def __init__(self, s3_client: Any, bucket: str) -> None:
        self._s3 = s3_client
        self._bucket = bucket

    def create_json(self, key: str, body: dict[str, Any]) -> str | None:
        """Create ``key`` only if absent. Returns its ETag, or None when it already exists."""
        try:
            response = self._s3.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=json.dumps(body).encode("utf-8"),
                ContentType="application/json",
                IfNoneMatch="*",
            )
        except ClientError as error:
            if _error_code(error) in _LOST_RACE_CODES:
                return None
            raise ConditionalStoreError(f"create of {key} failed: {error}") from error
        except BotoCoreError as error:
            raise ConditionalStoreError(f"create of {key} failed: {error}") from error
        return str(response["ETag"])

    def put_json(self, key: str, body: dict[str, Any]) -> None:
        """Write ``key`` unconditionally, replacing any earlier object."""
        try:
            self._s3.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=json.dumps(body).encode("utf-8"),
                ContentType="application/json",
            )
        except (ClientError, BotoCoreError) as error:
            raise ConditionalStoreError(f"write of {key} failed: {error}") from error

    def read_json(self, key: str) -> tuple[dict[str, Any], str] | None:
        """The parsed body and ETag of ``key``, or None when it does not exist."""
        try:
            response = self._s3.get_object(Bucket=self._bucket, Key=key)
            body = json.loads(response["Body"].read())
        except ClientError as error:
            if _error_code(error) in _MISSING_KEY_CODES:
                return None
            raise ConditionalStoreError(f"read of {key} failed: {error}") from error
        except (BotoCoreError, ValueError) as error:
            raise ConditionalStoreError(f"read of {key} failed: {error}") from error
        return body, str(response["ETag"])

    def replace_json(self, key: str, body: dict[str, Any], etag: str) -> str | None:
        """Overwrite ``key`` only while it still has ``etag``.

        Returns the new ETag, or None when the object changed or no longer exists.
        """
        try:
            response = self._s3.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=json.dumps(body).encode("utf-8"),
                ContentType="application/json",
                IfMatch=etag,
            )
        except ClientError as error:
            if _error_code(error) in _LOST_RACE_CODES | _MISSING_KEY_CODES:
                return None
            raise ConditionalStoreError(f"replace of {key} failed: {error}") from error
        except BotoCoreError as error:
            raise ConditionalStoreError(f"replace of {key} failed: {error}") from error
        return str(response["ETag"])

    def delete_if_match(self, key: str, etag: str) -> bool:
        """Delete ``key`` only while it still has ``etag``. False when it changed or is gone."""
        try:
            self._s3.delete_object(Bucket=self._bucket, Key=key, IfMatch=etag)
        except ClientError as error:
            if _error_code(error) in _LOST_RACE_CODES | _MISSING_KEY_CODES:
                return False
            raise ConditionalStoreError(f"conditional delete of {key} failed: {error}") from error
        except BotoCoreError as error:
            raise ConditionalStoreError(f"conditional delete of {key} failed: {error}") from error
        return True

    def delete(self, key: str) -> None:
        """Delete ``key`` unconditionally; deleting an absent key is not an error."""
        try:
            self._s3.delete_object(Bucket=self._bucket, Key=key)
        except (ClientError, BotoCoreError) as error:
            raise ConditionalStoreError(f"delete of {key} failed: {error}") from error

    def list_keys(
        self, prefix: str, start_after: str | None = None, limit: int = 1000
    ) -> list[str]:
        """Up to ``limit`` keys under ``prefix`` in key order, after ``start_after`` if given."""
        keys: list[str] = []
        request: dict[str, Any] = {"Bucket": self._bucket, "Prefix": prefix}
        if start_after is not None:
            request["StartAfter"] = start_after
        try:
            while len(keys) < limit:
                request["MaxKeys"] = min(_LIST_PAGE_SIZE, limit - len(keys))
                response = self._s3.list_objects_v2(**request)
                keys.extend(entry["Key"] for entry in response.get("Contents", []))
                if not response.get("IsTruncated"):
                    break
                request["ContinuationToken"] = response["NextContinuationToken"]
                request.pop("StartAfter", None)
        except (ClientError, BotoCoreError) as error:
            raise ConditionalStoreError(f"list of {prefix} failed: {error}") from error
        return keys[:limit]
