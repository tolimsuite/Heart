from __future__ import annotations

import json
import importlib.util
import os
from pathlib import Path
from typing import Any, Callable

from app.core.config.settings import Settings
from app.domain.ports.storage import ObjectStore
from app.infrastructure.status import DegradationTracker, fail_closed_backends, safe_reason


class LocalObjectStore(ObjectStore):
    """Filesystem-backed object store using logical ``local://`` URIs."""

    scheme = "local://"

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _relative_key(self, key: str) -> Path:
        clean = key.replace("\\", "/").lstrip("/")
        target = (self.root / clean).resolve()
        if target != self.root and self.root not in target.parents:
            raise ValueError("object key escapes the configured object store root")
        return target

    def _uri_to_path(self, uri: str) -> Path:
        if uri.startswith(self.scheme):
            key = uri[len(self.scheme) :]
        elif uri.startswith("local:"):
            key = uri[len("local:") :]
        else:
            key = uri
        return self._relative_key(key)

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        path = self._relative_key(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return f"{self.scheme}{path.relative_to(self.root).as_posix()}"

    def read_bytes(self, uri: str) -> bytes:
        return self._uri_to_path(uri).read_bytes()

    def exists(self, uri: str) -> bool:
        try:
            return self._uri_to_path(uri).exists()
        except ValueError:
            return False

    def healthcheck(self) -> bool:
        if not self.root.is_dir() or not os.access(self.root, os.R_OK | os.W_OK):
            raise ObjectStoreUnavailable("local_object_store_root_unavailable")
        return True

    def delete(self, uri: str) -> bool:
        try:
            path = self._uri_to_path(uri)
        except ValueError:
            return False
        if not path.exists() or not path.is_file():
            return False
        path.unlink()
        return True


class ObjectStoreUnavailable(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _endpoint_url(value: str | None) -> str | None:
    if not value:
        return None
    endpoint = value.strip()
    if not endpoint.startswith(("http://", "https://")):
        endpoint = f"http://{endpoint}"
    return endpoint.rstrip("/")


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


class S3ObjectStore(ObjectStore):
    """S3-compatible object store backed by an optional boto3 dependency."""

    scheme = "s3"

    def __init__(
        self,
        endpoint: str | None,
        access_key: str,
        secret_key: str,
        bucket: str,
        *,
        scheme: str | None = None,
        region: str = "us-east-1",
        client: Any | None = None,
        connect_timeout_seconds: int = 3,
    ) -> None:
        if not bucket:
            raise ObjectStoreUnavailable("missing_config:S3_BUCKET")
        self.endpoint = _endpoint_url(endpoint)
        self.access_key = access_key
        self.secret_key = secret_key
        self.bucket = bucket
        self.scheme = scheme or type(self).scheme
        self.region = region
        self.connect_timeout_seconds = max(1, int(connect_timeout_seconds or 1))
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            import boto3
            from botocore.config import Config
        except ImportError as exc:  # pragma: no cover - optional install
            raise ObjectStoreUnavailable("missing_dependency:boto3") from exc
        config = Config(
            connect_timeout=self.connect_timeout_seconds,
            read_timeout=self.connect_timeout_seconds,
            retries={"max_attempts": 1},
        )
        self._client = boto3.session.Session().client(
            "s3",
            endpoint_url=self.endpoint,
            aws_access_key_id=self.access_key,
            aws_secret_access_key=self.secret_key,
            region_name=self.region,
            config=config,
        )
        return self._client

    def _parse_uri(self, uri: str) -> tuple[str, str]:
        for prefix in (f"{self.scheme}://", "s3://", "minio://"):
            if uri.startswith(prefix):
                value = uri[len(prefix) :]
                bucket, _, key = value.partition("/")
                return bucket or self.bucket, key
        return self.bucket, uri.replace("\\", "/").lstrip("/")

    def put_bytes(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> str:
        bucket, object_key = self._parse_uri(key)
        if not object_key:
            raise ValueError("object key is required")
        self._get_client().put_object(
            Bucket=bucket,
            Key=object_key,
            Body=data,
            ContentType=content_type,
        )
        return f"{self.scheme}://{bucket}/{object_key}"

    def read_bytes(self, uri: str) -> bytes:
        bucket, object_key = self._parse_uri(uri)
        response = self._get_client().get_object(Bucket=bucket, Key=object_key)
        body = response.get("Body")
        data = body.read() if hasattr(body, "read") else body
        if isinstance(data, str):
            return data.encode("utf-8")
        return bytes(data or b"")

    def exists(self, uri: str) -> bool:
        bucket, object_key = self._parse_uri(uri)
        try:
            self._get_client().head_object(Bucket=bucket, Key=object_key)
            return True
        except Exception as exc:
            response = getattr(exc, "response", None)
            error = response.get("Error", {}) if isinstance(response, dict) else {}
            code = str(error.get("Code") or "")
            if code in {"404", "NoSuchKey", "NotFound", "NoSuchBucket"}:
                return False
            if isinstance(exc, (KeyError, FileNotFoundError)):
                return False
            raise

    def delete(self, uri: str) -> bool:
        bucket, object_key = self._parse_uri(uri)
        if not object_key:
            return False
        try:
            self._get_client().delete_object(Bucket=bucket, Key=object_key)
            return True
        except Exception as exc:
            response = getattr(exc, "response", None)
            error = response.get("Error", {}) if isinstance(response, dict) else {}
            if str(error.get("Code") or "") in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise

    def healthcheck(self) -> bool:
        try:
            self._get_client().head_bucket(Bucket=self.bucket)
        except Exception as exc:
            raise ObjectStoreUnavailable(
                f"s3_healthcheck_failed:{type(exc).__name__}"
            ) from exc
        return True


class MinioObjectStore(S3ObjectStore):
    """MinIO uses the S3 API with a minio:// logical URI scheme."""

    scheme = "minio"


MinIOObjectStore = MinioObjectStore


class FallbackObjectStore(ObjectStore):
    """Try a real object store and fall back to LocalObjectStore on failure."""

    def __init__(
        self,
        primary: ObjectStore,
        fallback: ObjectStore,
        *,
        on_degrade: Callable[[str], None] | None = None,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.on_degrade = on_degrade
        self._degraded = False
        self._reason: str | None = None

    @property
    def degraded(self) -> bool:
        return self._degraded

    @property
    def degradation_reason(self) -> str | None:
        return self._reason

    def _mark_degraded(self, exc: BaseException) -> None:
        self._degraded = True
        self._reason = safe_reason(exc, "object_store_unavailable")
        if self.on_degrade is not None:
            try:
                self.on_degrade(self._reason)
            except Exception:
                pass

    def put_bytes(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> str:
        try:
            return self.primary.put_bytes(key, data, content_type)
        except Exception as exc:
            self._mark_degraded(exc)
            return self.fallback.put_bytes(key, data, content_type)

    def read_bytes(self, uri: str) -> bytes:
        if uri.startswith(("local://", "local:")):
            return self.fallback.read_bytes(uri)
        try:
            return self.primary.read_bytes(uri)
        except Exception as exc:
            self._mark_degraded(exc)
            return self.fallback.read_bytes(uri)

    def exists(self, uri: str) -> bool:
        if uri.startswith(("local://", "local:")):
            return self.fallback.exists(uri)
        try:
            return self.primary.exists(uri)
        except Exception as exc:
            self._mark_degraded(exc)
            return self.fallback.exists(uri)

    def delete(self, uri: str) -> bool:
        if uri.startswith(("local://", "local:")):
            return self.fallback.delete(uri)
        try:
            return self.primary.delete(uri)
        except Exception as exc:
            self._mark_degraded(exc)
            return self.fallback.delete(uri)

    def healthcheck(self) -> bool:
        try:
            return bool(self.primary.healthcheck())
        except Exception as exc:
            self._mark_degraded(exc)
            raise


def build_object_store(
    settings: Settings,
    *,
    tracker: DegradationTracker | None = None,
    local: ObjectStore | None = None,
    client: Any | None = None,
) -> ObjectStore:
    """Build the configured object store, explicitly degrading to local."""

    fallback = local or LocalObjectStore(settings.object_dir)
    requested = settings.object_store.casefold()
    if requested in {"", "local"}:
        if tracker is not None:
            tracker.register(
                "object_store",
                requested="local",
                effective="local",
            )
        return fallback
    try:
        if (
            requested in {"minio", "s3"}
            and client is None
            and not _has_module("boto3")
        ):
            raise ObjectStoreUnavailable("missing_dependency:boto3")
        if requested == "minio":
            missing = [
                name
                for name, value in {
                    "MINIO_ENDPOINT": settings.minio_endpoint,
                    "MINIO_ACCESS_KEY": settings.minio_access_key,
                    "MINIO_SECRET_KEY": settings.minio_secret_key,
                    "MINIO_BUCKET": settings.minio_bucket,
                }.items()
                if not value
            ]
            if missing:
                raise ObjectStoreUnavailable(
                    "missing_config:" + ",".join(missing)
                )
            store = MinioObjectStore(
                settings.minio_endpoint,
                settings.minio_access_key or "",
                settings.minio_secret_key or "",
                settings.minio_bucket or "",
                client=client,
            )
        elif requested == "s3":
            missing = [
                name
                for name, value in {
                    "S3_ACCESS_KEY": settings.s3_access_key,
                    "S3_SECRET_KEY": settings.s3_secret_key,
                    "S3_BUCKET": settings.s3_bucket,
                }.items()
                if not value
            ]
            if missing:
                raise ObjectStoreUnavailable(
                    "missing_config:" + ",".join(missing)
                )
            store = S3ObjectStore(
                settings.s3_endpoint,
                settings.s3_access_key or "",
                settings.s3_secret_key or "",
                settings.s3_bucket or "",
                region=settings.s3_region,
                client=client,
            )
        else:
            raise ObjectStoreUnavailable(
                f"unsupported_object_store:{requested}"
            )
    except Exception as exc:
        if fail_closed_backends(settings):
            if tracker is not None:
                tracker.register(
                    "object_store",
                    requested=requested,
                    effective="unavailable",
                    degraded=True,
                    reason=safe_reason(exc, "object_store_unavailable"),
                )
            raise RuntimeError("production object store unavailable") from exc
        if tracker is not None:
            tracker.register(
                "object_store",
                requested=requested,
                effective="local",
                degraded=True,
                reason=safe_reason(exc, "object_store_unavailable"),
            )
        return fallback

    if tracker is not None:
        tracker.register(
            "object_store",
            requested=requested,
            effective=requested,
        )
    if fail_closed_backends(settings):
        return store
    return FallbackObjectStore(
        store,
        fallback,
        on_degrade=tracker.callback("object_store") if tracker else None,
    )


__all__ = [
    "FallbackObjectStore",
    "LocalObjectStore",
    "MinIOObjectStore",
    "MinioObjectStore",
    "ObjectStore",
    "ObjectStoreUnavailable",
    "S3ObjectStore",
    "build_object_store",
]
