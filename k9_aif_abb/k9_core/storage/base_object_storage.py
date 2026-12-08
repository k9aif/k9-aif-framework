# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

"""
BaseObjectStorage — ABB abstract contract for object/blob storage.

Inheritance hierarchy::

    BaseObjectStorage                   (contract — ABB, this file)
      └── LocalObjectStorageAdapter     (default: local filesystem, zero-dep)
      └── S3ObjectStorageAdapter        (S3 / MinIO, lazy boto3)
      └── IbmCosObjectStorageAdapter    (IBM COS, lazy ibm_boto3)
      └── MyObjectStore                 (SBB — extend for custom provider)

Overrideable surface
--------------------
``upload(bucket, key, data, metadata)``  — **abstract** — store binary data.
``download(bucket, key)``                — **abstract** — retrieve binary data.
``delete(bucket, key)``                  — **abstract** — remove object.
``list_objects(bucket, prefix)``         — **abstract** — list keys in bucket.
``get_uri(bucket, key)``                 — **abstract** — return a URI string for the stored object.
``exists(bucket, key)``                  — optional; default calls ``download()`` and catches.
``ensure_bucket(bucket)``                — optional (1.20); create the bucket if the store needs it. Default: nothing.
``set_expiry(bucket, prefix, days)``     — optional (1.20); expire objects under *prefix* after *days*.
                                          Default returns False ("not supported"); the caller then says so.
"""

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional


class BaseObjectStorage(ABC):
    """
    ABB contract for object/blob storage across any backend.

    The Router stores inbound documents here before publishing the event
    to a Kafka topic.  Downstream agents receive only the URI and use
    the same factory-provisioned adapter to retrieve the content.
    """

    # ── Abstract — implement in every adapter ─────────────────────────────

    @abstractmethod
    def upload(
        self,
        bucket: str,
        key: str,
        data: bytes,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Store binary *data* under *bucket*/*key*.

        Args:
            bucket:   logical container name
            key:      object key (path within the bucket)
            data:     raw bytes to store
            metadata: optional key-value pairs stored alongside the object

        Returns:
            URI string referencing the stored object.
        """
        raise NotImplementedError

    @abstractmethod
    def download(self, bucket: str, key: str) -> bytes:
        """Retrieve binary data for *bucket*/*key*.  Raises ``FileNotFoundError`` on miss."""
        raise NotImplementedError

    @abstractmethod
    def delete(self, bucket: str, key: str) -> None:
        """Remove the object at *bucket*/*key*; no-op if absent."""
        raise NotImplementedError

    @abstractmethod
    def list_objects(self, bucket: str, prefix: Optional[str] = None) -> List[str]:
        """List object keys in *bucket*, optionally filtered by *prefix*."""
        raise NotImplementedError

    @abstractmethod
    def get_uri(self, bucket: str, key: str) -> str:
        """Return a URI string for the stored object (e.g. ``s3://bucket/key``, ``file:///path``)."""
        raise NotImplementedError

    # ── Optional override ─────────────────────────────────────────────────

    def exists(self, bucket: str, key: str) -> bool:
        """Return True if *bucket*/*key* exists in the store, False if it does not.

        A store that cannot be reached (or refuses the request) raises (1.23): before, every
        error read as "not found", so a caller deciding on existence (e.g. whether a decision
        has a stored package to resume) acted on an outage as if the object were absent."""
        try:
            self.download(bucket, key)
            return True
        except (FileNotFoundError, KeyError):
            return False

    def ensure_bucket(self, bucket: str) -> None:
        """Create *bucket* if this store needs it to exist before an upload. Default: nothing to do."""
        return None

    def set_expiry(self, bucket: str, prefix: str, days: int) -> bool:
        """Expire objects under *prefix* in *bucket* after *days* days.

        Returns True when the store applied it, False when this store can't (the default). Only objects
        under *prefix* are affected, so a shared bucket keeps its other objects and rules.
        """
        return False
