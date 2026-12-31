"""Atomic state objects in an existing S3/R2 namespace; no resource provisioning."""

from __future__ import annotations

import base64
import hashlib
import re
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from pathlib import PurePosixPath

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from datumoj.rikolto.core.contracts import ContractError, PreconditionFailed, StateObject, StateObjectStore
from datumoj.rikolto.core.lease import LeaseError
from datumoj.rikolto.core.storage import StorageConfig, load_s3_credentials

_CONNECT_TIMEOUT_S, _READ_TIMEOUT_S = 10, 60
# One HTTP attempt, not one SDK call: every retry is re-checked before it is sent (the full
# 3-attempt call would outlast ttl * 2/3). The connect timeout also applies to the TLS
# handshake and to sending the body, hence three of them.
DELETE_ATTEMPT_BOUND = timedelta(seconds=3 * _CONNECT_TIMEOUT_S + _READ_TIMEOUT_S)


def probe_conditional_writes(store: S3StateObjectStore) -> dict:
    """Exercise real conditions on one disposable key; expose fixed labels only.

    Cleanup deliberately uses an unconditional DELETE: the very capability being
    tested may be broken. That DELETE can only target this invocation's probe.
    """
    key = f"probe/{uuid.uuid4().hex}"
    result = {"supported": False, "check": "put_if_absent_create"}
    try:
        etag = store.put_if_absent(key, b"initial")
        if store.get(key) != (b"initial", etag):
            return result
        result["check"] = "put_if_absent_existing"
        try:
            store.put_if_absent(key, b"unexpected")
        except PreconditionFailed:
            pass
        else:
            return result
        if store.get(key) != (b"initial", etag):
            return result

        result["check"] = "put_if_match_update"
        etag = store.put_if_match(key, b"updated", etag)
        if store.get(key) != (b"updated", etag):
            return result
        wrong = f'"{uuid.uuid4().hex}"'
        while wrong == etag:
            wrong = f'"{uuid.uuid4().hex}"'
        result["check"] = "put_if_match_wrong_etag"
        try:
            store.put_if_match(key, b"unexpected", wrong)
        except PreconditionFailed:
            pass
        else:
            return result
        if store.get(key) != (b"updated", etag):
            return result

        result.update(supported=True, check="complete")
        return result
    except Exception:  # noqa: BLE001 -- 能力探测必须将任意 SDK 失败转成不支持。
        return result
    finally:
        try:
            if isinstance(store, S3StateObjectStore):
                store._client.delete_object(Bucket=store._bucket, Key=store._key(key))
            else:
                found = store.get(key)
                if found is not None:
                    store.delete_if_match(key, found[1])
        except Exception:  # noqa: BLE001 -- 探测清理失败也必须阻止误报条件写入可用。
            # Preserve the original failing check. A successful probe whose
            # cleanup failed must also refuse the run.
            if result["supported"]:
                result.update(supported=False, check="cleanup")
            result["cleanup_failed"] = True


def check_key(key: str, *, prefix: bool = False) -> str:
    """Keys stay relative to the configured namespace, on every operation."""
    if not isinstance(key, str) or (not key and not prefix):
        raise ValueError("无效的相对对象键")
    parts = key.rstrip("/").split("/")
    if key and (PurePosixPath(key).is_absolute() or "\\" in key or ":" in key
                or any(p in {"", ".", ".."} for p in parts) or any(ord(c) < 32 for c in key)):
        raise ValueError("无效的相对对象键")
    return key


def _check_retired_key(key: str) -> None:
    check_key(key)
    if not (re.fullmatch(r"generations/[1-9][0-9]*\.json", key)
            or key.startswith(("copies/sha256/", "raw/"))):
        raise ValueError("清理只允许删除代次清单和内容对象")


def _guarded_delete[T](store: StateObjectStore, check: Callable[[], None],
                       require_remaining: Callable[[timedelta], None] | None,
                       keep_until_expiry: Callable[[], None] | None, send: Callable[[], T]) -> T:
    """Start each attempt of one delete only with enough lease left.

    This cannot promise that the server is done when the client returns. After a retry or
    an error that leaves the outcome open, the lease is kept until it expires.
    """
    attempts = 0

    def guard() -> None:
        check()
        if require_remaining is not None:
            require_remaining(DELETE_ATTEMPT_BOUND)

    def guard_attempt() -> None:
        nonlocal attempts
        attempts += 1
        guard()

    guard()
    scope = getattr(store, "guard_delete_attempts", None)
    unknown = False
    try:
        with scope(guard_attempt) if scope else nullcontext():
            return send()
    except (LeaseError, PreconditionFailed):
        raise  # Refused before sending, or the store confirmed that nothing changed.
    except (ContractError, KeyboardInterrupt, SystemExit):
        unknown = True  # Includes explicit rejections: the adapter does not tell them apart.
        raise
    finally:
        if keep_until_expiry is not None and (unknown or attempts > 1):
            keep_until_expiry()


def delete_retired_object(store: StateObjectStore, obj: StateObject, check: Callable[[], None],
                          require_remaining: Callable[[timedelta], None] | None = None,
                          keep_until_expiry: Callable[[], None] | None = None) -> None:
    """Leased deletion of immutable garbage only; never a coordination object.

    R2 may ignore DELETE conditions. The lease and immutable namespaces provide
    the safety boundary here; current and lease coordination still use PUT CAS.
    """
    _check_retired_key(obj.key)
    _guarded_delete(store, check, require_remaining, keep_until_expiry,
                    lambda: store.delete_if_match(obj.key, obj.etag))


def delete_retired_objects(store: StateObjectStore, objects: list[StateObject], check: Callable[[], None],
                           require_remaining: Callable[[timedelta], None] | None = None,
                           keep_until_expiry: Callable[[], None] | None = None,
                           ) -> Iterator[tuple[list[StateObject], int]]:
    """Yield confirmed deletions and failure counts, stopping at the first failed batch.

    The caller's check enforces the lease and time budget before each request;
    ``require_remaining`` and ``keep_until_expiry`` come from a maintained lease; see
    ``_guarded_delete``.
    Stores without the optional bulk method retain conditional single deletion.
    """
    delete_many = getattr(store, "delete_objects", None)
    batch_size = 200 if callable(delete_many) else 1
    for offset in range(0, len(objects), batch_size):
        batch = objects[offset:offset + batch_size]
        for obj in batch:
            _check_retired_key(obj.key)
        if callable(delete_many):
            keys = [obj.key for obj in batch]
            deleted_keys = _guarded_delete(store, check, require_remaining, keep_until_expiry,
                                           lambda keys=keys: delete_many(keys))
            deleted = [obj for obj in batch if obj.key in deleted_keys]
        else:
            delete_retired_object(store, batch[0], check, require_remaining, keep_until_expiry)
            deleted = batch
        failures = len(batch) - len(deleted)
        yield deleted, failures
        if failures:
            return


class S3StateObjectStore:
    """StateObjectStore, with server-validated writes and opaque service ETags."""

    _delete_guard: Callable[[], None] | None = None

    def __init__(self, config: StorageConfig):
        if not config.s3_endpoint or not config.s3_bucket:
            raise ValueError("状态存储需要 DATUMOJ_S3_ENDPOINT 和 DATUMOJ_S3_BUCKET")
        access_key, secret_key = load_s3_credentials()
        self._bucket = config.s3_bucket
        self._listed_keys: set[str] = set()
        self._prefix = config.s3_prefix.strip("/")
        check_key(self._prefix, prefix=True)
        try:
            self._client = boto3.client(
                "s3", endpoint_url=config.s3_endpoint, region_name=config.s3_region,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
                config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                              max_pool_connections=16, connect_timeout=_CONNECT_TIMEOUT_S,
                              read_timeout=_READ_TIMEOUT_S, retries={"max_attempts": 2}),
            )
        except (BotoCoreError, ValueError):
            raise ContractError("S3 状态客户端初始化失败") from None
        for operation in ("DeleteObject", "DeleteObjects"):
            self._client.meta.events.register_first(f"before-send.s3.{operation}", self._before_delete_attempt)

    @contextmanager
    def guard_delete_attempts(self, guard: Callable[[], None]) -> Iterator[None]:
        """Re-run ``guard`` before every DELETE attempt, including SDK retries."""
        self._delete_guard = guard
        try:
            yield
        finally:
            self._delete_guard = None

    def _before_delete_attempt(self, **_) -> None:
        if self._delete_guard is not None:
            self._delete_guard()

    def _key(self, key: str, *, prefix: bool = False) -> str:
        check_key(key, prefix=prefix)
        return (self._prefix + "/" if self._prefix else "") + key

    @staticmethod
    def _error(exc: ClientError, *, conditional: bool = False, missing: bool = False) -> bool:
        code = exc.response.get("Error", {}).get("Code")
        if conditional and code in {"PreconditionFailed", "412", "NoSuchKey", "404", "NotFound"}:
            raise PreconditionFailed("S3 状态条件不满足") from None
        if missing and code in {"NoSuchKey", "404", "NotFound"}:
            return True
        raise ContractError("S3 状态操作失败") from None

    def get(self, key: str) -> tuple[bytes, str] | None:
        full = self._key(key)
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=full)
            with response["Body"] as body:
                return body.read(), response["ETag"]
        except ClientError as exc:
            self._error(exc, missing=True)
            return None
        except BotoCoreError:
            raise ContractError("S3 状态下载失败") from None

    def _put(self, key: str, data: bytes, **conditions: str) -> str:
        full = self._key(key)
        # The service validates bytes in transit. Never GET a potentially multi-GB
        # content object after PUT, including when conditional creation loses.
        checksum = base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")
        try:
            response = self._client.put_object(
                Bucket=self._bucket, Key=full, Body=data, ChecksumSHA256=checksum, **conditions,
            )
            return response["ETag"]
        except ClientError as exc:
            self._error(exc, conditional=bool(conditions))
            raise AssertionError("unreachable")
        except BotoCoreError:
            raise ContractError("S3 状态上传失败") from None

    def put(self, key: str, data: bytes) -> None:
        self._put(key, data)

    def put_if_absent(self, key: str, data: bytes) -> str:
        return self._put(key, data, IfNoneMatch="*")

    def put_if_match(self, key: str, data: bytes, etag: str) -> str:
        return self._put(key, data, IfMatch=etag)

    def delete_if_match(self, key: str, etag: str) -> None:
        # Some services (e.g. R2) ignore DELETE If-Match; never use it for coordination.
        full = self._key(key)
        # S3 treats DELETE of an absent key as success, even with IfMatch.
        # Reuse a leased inventory for GC; otherwise HEAD checks the absent-key contract.
        if key not in self._listed_keys and not self.exists(key):
            raise PreconditionFailed("S3 状态条件不满足")
        try:
            self._client.delete_object(Bucket=self._bucket, Key=full, IfMatch=etag)
            self._listed_keys.discard(key)
        except ClientError as exc:
            self._error(exc, conditional=True)
        except BotoCoreError:
            raise ContractError("S3 状态删除失败") from None

    def delete_objects(self, keys: list[str]) -> set[str]:
        """Delete one leased GC batch, returning only explicitly confirmed keys.

        Immutable garbage uses the lease as its boundary, since R2 may ignore
        DELETE conditions. Coordination keys are rejected before any SDK call.
        """
        if not 1 <= len(keys) <= 200:
            raise ValueError("清理批次需要 1 到 200 个对象键")
        for key in keys:
            _check_retired_key(key)
        full_keys = {self._key(key): key for key in keys}
        try:
            response = self._client.delete_objects(
                Bucket=self._bucket,
                Delete={"Objects": [{"Key": key} for key in full_keys], "Quiet": False},
            )
        except (ClientError, BotoCoreError):
            raise ContractError("S3 状态批量删除失败") from None
        failed = {entry["Key"] for entry in response.get("Errors", [])}
        deleted = {full_keys[entry["Key"]] for entry in response.get("Deleted", [])
                   if entry["Key"] in full_keys and entry["Key"] not in failed}
        self._listed_keys.difference_update(deleted)
        return deleted

    def exists(self, key: str) -> bool:
        full = self._key(key)
        try:
            self._client.head_object(Bucket=self._bucket, Key=full)
            return True
        except ClientError as exc:
            self._error(exc, missing=True)
            return False
        except BotoCoreError:
            raise ContractError("S3 状态检查失败") from None

    def list(self, prefix: str = "") -> list[str]:
        full = self._key(prefix, prefix=True)
        base = self._prefix + "/" if self._prefix else ""
        try:
            pages = self._client.get_paginator("list_objects_v2").paginate(Bucket=self._bucket, Prefix=full)
            return sorted(obj["Key"][len(base):] for page in pages for obj in page.get("Contents", []))
        except (ClientError, BotoCoreError):
            raise ContractError("S3 状态列举失败") from None

    def list_objects(self, prefix: str = "") -> list[StateObject]:
        full = self._key(prefix, prefix=True)
        base = self._prefix + "/" if self._prefix else ""
        try:
            pages = self._client.get_paginator("list_objects_v2").paginate(Bucket=self._bucket, Prefix=full)
            objects = sorted((StateObject(obj["Key"][len(base):], obj["Size"], obj["ETag"])
                              for page in pages for obj in page.get("Contents", [])), key=lambda obj: obj.key)
            self._listed_keys = {obj.key for obj in objects}
            return objects
        except (ClientError, BotoCoreError):
            raise ContractError("S3 状态列举失败") from None
