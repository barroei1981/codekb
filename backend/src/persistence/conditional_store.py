"""JSON objects in the KB bucket claimed and changed with S3 conditional writes.

Cross-replica coordination (space lock, leases) rests on two S3 guarantees: a create
with ``If-None-Match: *`` succeeds for exactly one writer, and a write or delete with
``If-Match`` succeeds only while the object still has the ETag the caller read.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

logger = logging.getLogger(__name__)

# S3 answers 412 when the precondition fails and 409 when conditional writes to the same
# key collide in flight; both mean "another writer won".
_LOST_RACE_CODES = frozenset({"PreconditionFailed", "ConditionalRequestConflict"})
_MISSING_KEY_CODES = frozenset({"NoSuchKey", "404"})
_LIST_PAGE_SIZE = 1000
_DELETE_BATCH_SIZE = 1000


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
        """Up to limit keys under prefix in key order, after start_after if given."""
        return [entry["Key"] for entry in self._list_entries(prefix, start_after, limit)]

    def list_modified(self, prefix: str, limit: int = 1000) -> list[tuple[str, datetime]]:
        """Up to limit keys under prefix in key order, each with its last-modified time."""
        return [
            (entry["Key"], entry["LastModified"])
            for entry in self._list_entries(prefix, None, limit)
        ]

    def list_child_prefixes(self, prefix: str) -> list[str]:
        """The distinct next-level prefixes under prefix, each ending in /, in order."""
        prefixes: list[str] = []
        request: dict[str, Any] = {"Bucket": self._bucket, "Prefix": prefix, "Delimiter": "/"}
        try:
            while True:
                response = self._s3.list_objects_v2(**request)
                prefixes.extend(entry["Prefix"] for entry in response.get("CommonPrefixes", []))
                if not response.get("IsTruncated"):
                    return prefixes
                request["ContinuationToken"] = response["NextContinuationToken"]
        except (ClientError, BotoCoreError) as error:
            raise ConditionalStoreError(f"list of {prefix} failed: {error}") from error

    def delete_keys(self, keys: list[str]) -> list[str]:
        """Delete the keys in batches of 1000 and return those S3 refused to delete."""
        refused: list[str] = []
        try:
            for start in range(0, len(keys), _DELETE_BATCH_SIZE):
                batch = keys[start : start + _DELETE_BATCH_SIZE]
                response = self._s3.delete_objects(
                    Bucket=self._bucket,
                    Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True},
                )
                refused.extend(entry["Key"] for entry in response.get("Errors", []))
        except (ClientError, BotoCoreError) as error:
            raise ConditionalStoreError(f"batch delete failed: {error}") from error
        return refused

    def _list_entries(
        self, prefix: str, start_after: str | None, limit: int
    ) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        request: dict[str, Any] = {"Bucket": self._bucket, "Prefix": prefix}
        if start_after is not None:
            request["StartAfter"] = start_after
        try:
            while len(entries) < limit:
                request["MaxKeys"] = min(_LIST_PAGE_SIZE, limit - len(entries))
                response = self._s3.list_objects_v2(**request)
                entries.extend(response.get("Contents", []))
                if not response.get("IsTruncated"):
                    break
                request["ContinuationToken"] = response["NextContinuationToken"]
                request.pop("StartAfter", None)
        except (ClientError, BotoCoreError) as error:
            raise ConditionalStoreError(f"list of {prefix} failed: {error}") from error
        return entries[:limit]
