from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import TYPE_CHECKING, BinaryIO, Literal

import aioboto3
from aiobotocore.config import AioConfig
from botocore.exceptions import BotoCoreError, ClientError

from app.config import settings
from app.integrations import record_failure, record_ok

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client
    from types_aiobotocore_s3.type_defs import ObjectIdentifierTypeDef

logger = logging.getLogger(__name__)

_session = aioboto3.Session(
    aws_access_key_id=settings.s3_access_key,
    aws_secret_access_key=settings.s3_secret_key,
    region_name=settings.s3_region,
)

# botocore >=1.36 sends a CRC32 checksum with aws-chunked trailers on every
# request by default. Non-AWS S3 (Hetzner/MinIO/Ceph) reject the new headers
# and return SignatureDoesNotMatch, so only send checksums when required.
# AioConfig rather than botocore's Config: it is the subclass aiobotocore
# actually expects, and the one the client overloads are typed against.
_config = AioConfig(
    request_checksum_calculation="when_required",
    response_checksum_validation="when_required",
)


# Every call below opens the client through _open(). endpoint_url=None is what
# "use AWS" means to botocore, so one spelling covers MinIO and real S3 — and
# passing the arguments explicitly instead of splatting a dict is what keeps
# the typed overloads in types-aioboto3 resolvable.
def _open() -> AbstractAsyncContextManager[S3Client]:
    return _session.client("s3", endpoint_url=settings.s3_endpoint_url, config=_config)


def describe_error(exc: ClientError | BotoCoreError) -> str:
    """What the System page keeps of a failure: the error code only, never the
    key or the store's answer."""
    if isinstance(exc, ClientError):
        return f"The object store answered {exc.response['Error']['Code']}"
    return f"The object store could not be reached ({type(exc).__name__})"


class StorageEraseError(RuntimeError):
    """Some versions of an object could not be deleted."""

    def __init__(self, message: str, code: str = "?") -> None:
        super().__init__(message)
        # The store's error code; unlike the message, it is safe to show.
        self.code = code


# What the System page combines into its one object-store entry. The first is
# whether the store can be reached and takes the credentials; the others are what
# it refused to do, kept apart so that a download that works does not hide an
# erase that is refused.
OUTCOME_KEYS = (
    "object_store",
    "object_store_read",
    "object_store_write",
    "object_store_erase",
)


# Answers that are about the credentials or the store itself, not about the
# right to do one operation. A good test proves these are over.
_STORE_FAULTS = frozenset(
    {
        "ExpiredToken",
        "InternalError",
        "InvalidAccessKeyId",
        "InvalidToken",
        "NoSuchBucket",
        "RequestTimeTooSkewed",
        "RequestTimeout",
        "ServiceUnavailable",
        "SignatureDoesNotMatch",
        "SlowDown",
        "Throttling",
    }
)


def _failure_key(code: str, operation_key: str, status: int = 0) -> str:
    return "object_store" if code in _STORE_FAULTS or status >= 500 else operation_key


@asynccontextmanager
async def _client(
    operation: Literal["read", "write", "erase"], *, proven: Callable[[], bool] = lambda: True
) -> AsyncIterator[S3Client]:
    """A client whose use is recorded for the System page (app/integrations.py).

    `proven` says whether a block that ends well really did the operation; if it
    did not, only that the store answered is noted.
    """
    key = f"object_store_{operation}"
    try:
        async with _open() as s3:
            yield s3
    except ClientError as exc:
        # A missing object says nothing about the store.
        code = exc.response["Error"]["Code"]
        if code not in ("NoSuchKey", "404"):
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
            await record_failure(_failure_key(code, key, status), describe_error(exc))
        raise
    except BotoCoreError as exc:
        await record_failure("object_store", describe_error(exc))
        raise
    except StorageEraseError as exc:
        await record_failure(_failure_key(exc.code, key), f"The object store answered {exc.code}")
        raise
    await record_ok(*(("object_store", key) if proven() else ("object_store",)))


async def check_bucket() -> None:
    """HEAD the bucket, raising as botocore does: the System page's test."""
    async with _open() as s3:
        await s3.head_bucket(Bucket=settings.s3_bucket)


async def check_storage() -> None:
    """Called once at startup. Verifies bucket exists and versioning is enabled;
    logs a warning if not."""
    async with _open() as s3:
        try:
            await s3.head_bucket(Bucket=settings.s3_bucket)
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            logger.error(
                "S3 bucket '%s' is not accessible (code %s). Document uploads will fail.",
                settings.s3_bucket,
                code,
            )
            return
        try:
            resp = await s3.get_bucket_versioning(Bucket=settings.s3_bucket)
            status = resp.get("Status", "")
            if status != "Enabled":
                logger.warning(
                    "S3 bucket '%s' does not have versioning enabled (status: '%s'). "
                    "Old document versions will not be preserved on content replacement.",
                    settings.s3_bucket,
                    status or "Suspended/Off",
                )
        except ClientError as exc:
            logger.warning(
                "Could not check versioning for bucket '%s': %s",
                settings.s3_bucket,
                exc,
            )


async def put_object(key: str, data: bytes, content_type: str) -> None:
    async with _client("write") as s3:
        await s3.put_object(
            Bucket=settings.s3_bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
        )


async def put_object_stream(key: str, fileobj: BinaryIO, content_type: str) -> None:
    """Upload straight from a file-like object.

    aioboto3 pulls the object in parts and switches to a multipart upload past
    8 MB, so the body never has to exist in memory as one blob the way
    put_object's `bytes` argument does. The caller keeps the file positioned at
    the start."""
    async with _client("write") as s3:
        await s3.upload_fileobj(
            fileobj,
            settings.s3_bucket,
            key,
            ExtraArgs={"ContentType": content_type},
        )


async def get_object_stream(key: str) -> AsyncIterator[bytes]:
    async with _client("read") as s3:
        response = await s3.get_object(Bucket=settings.s3_bucket, Key=key)
        async for chunk in response["Body"]:
            yield chunk


# DeleteObjects takes at most this many keys per request.
_DELETE_BATCH = 1000


async def delete_object_all_versions(key: str) -> None:
    """Erase `key` for good: every version and every delete marker.

    A plain DeleteObject on a versioned bucket only writes a delete marker and
    leaves every earlier version readable by its VersionId. This lists the
    versions and deletes each one by id, so nothing of the object is left.

    The listing is by prefix, so only entries whose key is exactly `key` are
    taken: erasing `<key>` must not touch `<key>_preview`. An unversioned
    bucket lists its one object with VersionId "null", which deletes the same
    way. Raises StorageEraseError if the store refuses any version, so the
    caller can keep its row and the erase can be retried.
    """
    targets: list[ObjectIdentifierTypeDef] = []
    # With nothing to delete, the right to delete was not tried.
    async with _client("erase", proven=lambda: bool(targets)) as s3:
        paginator = s3.get_paginator("list_object_versions")
        async for page in paginator.paginate(Bucket=settings.s3_bucket, Prefix=key):
            for entry in [*page.get("Versions", []), *page.get("DeleteMarkers", [])]:
                if entry.get("Key") == key and "VersionId" in entry:
                    targets.append({"Key": key, "VersionId": entry["VersionId"]})

        for start in range(0, len(targets), _DELETE_BATCH):
            batch = targets[start : start + _DELETE_BATCH]
            response = await s3.delete_objects(
                Bucket=settings.s3_bucket,
                Delete={"Objects": batch, "Quiet": True},
            )
            errors = response.get("Errors", [])
            if errors:
                first = errors[0]
                raise StorageEraseError(
                    f"Could not erase {len(errors)} version(s) of '{key}': "
                    f"{first.get('Code', '?')} {first.get('Message', '')}".rstrip(),
                    first.get("Code", "?"),
                )
