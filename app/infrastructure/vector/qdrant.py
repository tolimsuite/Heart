"""Lazy, optional Qdrant VectorStore adapter (V3-1).

The qdrant-client package is an optional dependency and is imported only when
the adapter is actually used. On any failure the adapter marks itself degraded
and delegates to the configured fallback store (sqlite/pgvector). No external
call happens on the default local/sqlite path.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from app.domain.ids import iso_now
from app.domain.models.vector import VectorHit
from app.domain.ports.vector import VectorStore
from app.infrastructure.status import safe_reason
from app.infrastructure.vector.pgvector import _embed_text


class QdrantUnavailable(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


_COLUMN_FIELDS = ("tenant_id", "user_id", "project_id", "canvas_id", "memory_type", "status")
_TIME_FIELDS = {"created_at", "updated_at", "valid_time", "transaction_time"}


def has_qdrant_client() -> bool:
    try:
        return importlib.util.find_spec("qdrant_client") is not None
    except (ImportError, ValueError):
        return False


def _to_epoch(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _point_id(item_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"heart:vector:{item_id}"))


def _time_condition(time_key: str, spec: Any) -> dict[str, Any] | None:
    field = "updated_at" if time_key == "time_range" else time_key
    start = end = None
    if isinstance(spec, dict):
        raw_field = str(spec.get("field") or field).rsplit(".", 1)[-1]
        field = raw_field if raw_field in _TIME_FIELDS else "updated_at"
        start = spec.get(
            "start", spec.get("from", spec.get("gte", spec.get("after")))
        )
        end = spec.get("end", spec.get("to", spec.get("lte", spec.get("before"))))
        point = spec.get("at", spec.get("as_of"))
        if point is not None and start is None and end is None:
            start = point
            end = point
    elif isinstance(spec, (list, tuple)) and len(spec) == 2:
        start, end = spec
    elif isinstance(spec, (str, int, float)):
        start = spec
        end = spec
    else:
        return None
    start_ts = _to_epoch(start) if start is not None else None
    end_ts = _to_epoch(end) if end is not None else None
    use_ts = (
        (start is None or start_ts is not None)
        and (end is None or end_ts is not None)
        and (start is not None or end is not None)
    )
    range_values: dict[str, Any] = {}
    if start is not None:
        range_values["gte"] = start_ts if use_ts else start
    if end is not None:
        range_values["lte"] = end_ts if use_ts else end
    if not range_values:
        return None
    return {"key": f"{field}_ts" if use_ts else field, "range": range_values}


def build_qdrant_filter(filters: dict[str, Any] | None) -> dict[str, Any] | None:
    """Build a Qdrant-compatible filter dict (plain wire format)."""

    data = dict(filters or {})
    must: list[dict[str, Any]] = []
    for key in _COLUMN_FIELDS:
        value = data.pop(key, None)
        if value is None:
            continue
        if isinstance(value, (list, tuple, set)):
            values = [item for item in value if item is not None]
            if values:
                must.append({"key": key, "match": {"any": values}})
        else:
            must.append({"key": key, "match": {"value": value}})
    memory_types = data.pop("memory_types", None)
    if memory_types is not None:
        values = (
            list(memory_types)
            if isinstance(memory_types, (list, tuple, set))
            else [memory_types]
        )
        values = [value for value in values if value is not None]
        if values:
            must.append({"key": "memory_type", "match": {"any": values}})
    for time_key in ("time_range", "valid_time", "transaction_time"):
        spec = data.pop(time_key, None)
        if spec is None:
            continue
        condition = _time_condition(time_key, spec)
        if condition is not None:
            must.append(condition)
    # Remaining keys are treated as flat payload equality filters.
    for key, value in data.items():
        if value is None:
            continue
        if isinstance(value, (list, tuple, set)):
            values = [
                item
                for item in value
                if isinstance(item, (str, int, float, bool))
            ]
            if values:
                must.append({"key": key, "match": {"any": values}})
        elif isinstance(value, (str, int, float, bool)):
            must.append({"key": key, "match": {"value": value}})
    return {"must": must} if must else None


def _payload_for(
    item_id: str, text: str, metadata: dict[str, Any] | None
) -> dict[str, Any]:
    metadata = dict(metadata or {})
    payload: dict[str, Any] = {"item_id": item_id, "text": text}
    for key, value in metadata.items():
        if isinstance(value, (str, int, float, bool)):
            payload[key] = value
    for key in _COLUMN_FIELDS:
        if metadata.get(key) is not None:
            payload[key] = metadata[key]
    now = iso_now()
    for key in ("created_at", "updated_at"):
        if payload.get(key) is None:
            payload[key] = metadata.get(key) or now
    for key in _TIME_FIELDS:
        value = payload.get(key) or metadata.get(key)
        if value is not None:
            payload[key] = value
            timestamp = _to_epoch(value)
            if timestamp is not None:
                payload[f"{key}_ts"] = timestamp
    payload["metadata"] = metadata
    return payload


def _point_payload(point: Any) -> tuple[Any, dict[str, Any]]:
    payload = getattr(point, "payload", None)
    if payload is None and isinstance(point, dict):
        payload = point.get("payload")
    if not isinstance(payload, dict):
        payload = {}
    point_id = getattr(point, "id", None)
    if point_id is None and isinstance(point, dict):
        point_id = point.get("id")
    return point_id, payload


def _score_of(point: Any, default: float) -> float:
    raw = None
    if isinstance(point, dict):
        raw = point.get("score")
    elif hasattr(point, "score"):
        raw = getattr(point, "score")
    try:
        return float(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default


class QdrantVectorStore(VectorStore):
    """Qdrant-backed VectorStore with automatic sqlite/pgvector fallback."""

    def __init__(
        self,
        url: str | None = None,
        api_key: str | None = None,
        *,
        collection_name: str = "memory_gateway",
        dimensions: int = 96,
        fallback: VectorStore | None = None,
        client: Any | None = None,
        timeout_seconds: float = 2.0,
        on_degrade: Callable[[str], None] | None = None,
        fail_closed: bool = False,
    ) -> None:
        self.url = (url or "").strip().rstrip("/") or None
        self.api_key = (api_key or "").strip() or None
        self.collection_name = collection_name or "memory_gateway"
        self.dimensions = max(1, int(dimensions or 96))
        self.fallback = fallback
        self._client = client
        self.timeout_seconds = max(0.1, float(timeout_seconds or 2.0))
        self.on_degrade = on_degrade
        self.fail_closed = bool(fail_closed)
        self.requested_backend = "qdrant"
        self.effective_backend = "qdrant"
        self._degraded = False
        self._degradation_reason: str | None = None
        self._notified = False
        self._collection_ready = False
        if client is None and not self.url:
            self._mark_degraded("missing_config:QDRANT_URL")
        elif client is None and not has_qdrant_client():
            self._mark_degraded("missing_dependency:qdrant_client")

    @property
    def degraded(self) -> bool:
        return self._degraded

    @property
    def degradation_reason(self) -> str | None:
        return self._degradation_reason

    def _mark_degraded(self, reason: str) -> None:
        self._degraded = True
        self.effective_backend = "unavailable" if self.fail_closed else "local"
        self._degradation_reason = reason[:200]
        if self.on_degrade is not None and not self._notified:
            self._notified = True
            try:
                self.on_degrade(self._degradation_reason)
            except Exception:
                pass
        if self.fail_closed:
            raise RuntimeError("production vector store unavailable")

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self.url:
            raise QdrantUnavailable("missing_config:QDRANT_URL")
        try:
            from qdrant_client import QdrantClient  # lazy optional import
        except ImportError as exc:  # pragma: no cover - optional install
            raise QdrantUnavailable("missing_dependency:qdrant_client") from exc
        self._client = QdrantClient(
            url=self.url,
            api_key=self.api_key,
            timeout=self.timeout_seconds,
        )
        return self._client

    def probe(self) -> bool:
        """Lightweight startup connection check (raises on failure)."""

        client = self._get_client()
        getter = getattr(client, "get_collections", None)
        if callable(getter):
            getter()
        return True

    def _ensure_collection(self, client: Any) -> None:
        if self._collection_ready:
            return
        exists_fn = getattr(client, "collection_exists", None)
        exists = None
        if callable(exists_fn):
            try:
                exists = bool(exists_fn(self.collection_name))
            except Exception:
                exists = None
        if exists is False:
            try:
                models = importlib.import_module("qdrant_client.models")
                params = models.VectorParams(
                    size=self.dimensions,
                    distance=models.Distance.COSINE,
                )
                client.create_collection(
                    collection_name=self.collection_name,
                    vectors_config=params,
                )
            except Exception as exc:
                raise QdrantUnavailable(
                    safe_reason(exc, "qdrant_collection_unavailable")
                ) from exc
        self._collection_ready = True

    def _point(self, point_id: str, vector: list[float], payload: dict[str, Any]) -> Any:
        try:
            models = importlib.import_module("qdrant_client.models")
            return models.PointStruct(id=point_id, vector=vector, payload=payload)
        except Exception:
            return {"id": point_id, "vector": vector, "payload": payload}

    def embed(self, text: str) -> list[float]:
        if self.fallback is not None:
            try:
                return self.fallback.embed(text)
            except Exception:
                pass
        return _embed_text(text, self.dimensions)

    # ------------------------------------------------------------------
    # VectorStore contract
    # ------------------------------------------------------------------
    def upsert(
        self,
        item_id: str,
        text: str,
        metadata: dict[str, Any] | None = None,
        vector: list[float] | None = None,
    ) -> None:
        metadata = dict(metadata or {})
        values = list(vector) if vector is not None else self.embed(text)
        if self.fallback is not None:
            try:
                self.fallback.upsert(item_id, text, metadata, vector=values)
            except Exception:
                pass
        if self._degraded:
            return
        try:
            client = self._get_client()
            self._ensure_collection(client)
            point_id = _point_id(item_id)
            payload = _payload_for(item_id, text, metadata)
            vector = values
            point = self._point(point_id, vector, payload)
            client.upsert(
                collection_name=self.collection_name,
                points=[point],
            )
            self.effective_backend = "qdrant"
        except Exception as exc:
            self._mark_degraded(safe_reason(exc, "qdrant_upsert_failed"))

    @staticmethod
    def _points_from_response(response: Any) -> list[Any]:
        if response is None:
            return []
        points = getattr(response, "points", None)
        if points is not None:
            return list(points)
        if isinstance(response, tuple):
            return list(response[0] or []) if response else []
        if isinstance(response, dict):
            return list(response.get("result") or response.get("points") or [])
        if isinstance(response, list):
            return response
        return []

    def _hit_from_point(self, point: Any, default_score: float) -> VectorHit:
        point_id, payload = _point_payload(point)
        metadata = payload.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {
                key: value
                for key, value in payload.items()
                if key not in {"item_id", "text", "metadata"}
            }
        item_id = payload.get("item_id") or str(point_id)
        return VectorHit(
            item_id=str(item_id),
            score=round(_score_of(point, default_score), 6),
            metadata=metadata,
            text=str(payload.get("text") or ""),
        )

    def search(
        self,
        query_text: str,
        top_k: int = 10,
        filters: dict | None = None,
        query_vector: list[float] | None = None,
    ) -> list[VectorHit]:
        if self._degraded:
            return self._fallback_search(query_text, top_k, filters, query_vector)
        try:
            client = self._get_client()
            qfilter = build_qdrant_filter(filters)
            vector = list(query_vector) if query_vector is not None else self.embed(query_text)
            limit = max(1, int(top_k))
            if callable(getattr(client, "query_points", None)):
                response = client.query_points(
                    collection_name=self.collection_name,
                    query=vector,
                    query_filter=qfilter,
                    limit=limit,
                    with_payload=True,
                )
                points = self._points_from_response(response)
            else:
                points = list(
                    client.search(
                        collection_name=self.collection_name,
                        query_vector=vector,
                        query_filter=qfilter,
                        limit=limit,
                        with_payload=True,
                    )
                    or []
                )
            hits = [self._hit_from_point(point, 0.0) for point in points]
            hits.sort(key=lambda hit: hit.score, reverse=True)
            return hits[:limit]
        except Exception as exc:
            self._mark_degraded(safe_reason(exc, "qdrant_search_failed"))
            return self._fallback_search(query_text, top_k, filters, query_vector)

    def filter_search(
        self, filters: dict | None = None, top_k: int = 100
    ) -> list[VectorHit]:
        if self._degraded:
            return self._fallback_filter_search(filters, top_k)
        try:
            client = self._get_client()
            qfilter = build_qdrant_filter(filters)
            limit = max(1, int(top_k))
            response = client.scroll(
                collection_name=self.collection_name,
                scroll_filter=qfilter,
                limit=limit,
                with_payload=True,
            )
            points = self._points_from_response(response)
            return [
                self._hit_from_point(point, 1.0) for point in points
            ][:limit]
        except Exception as exc:
            self._mark_degraded(
                safe_reason(exc, "qdrant_filter_search_failed")
            )
            return self._fallback_filter_search(filters, top_k)

    def delete(self, item_id: str) -> None:
        if self.fallback is not None:
            try:
                self.fallback.delete(item_id)
            except Exception:
                pass
        if self._degraded:
            return
        try:
            client = self._get_client()
            client.delete(
                collection_name=self.collection_name,
                points_selector=[_point_id(item_id)],
            )
        except Exception as exc:
            self._mark_degraded(safe_reason(exc, "qdrant_delete_failed"))

    # ------------------------------------------------------------------
    # Fallback delegation
    # ------------------------------------------------------------------
    def _fallback_search(
        self,
        query_text: str,
        top_k: int,
        filters: dict | None,
        query_vector: list[float] | None = None,
    ) -> list[VectorHit]:
        if self.fallback is None:
            return []
        if query_vector is not None:
            return self.fallback.search(
                query_text, top_k=top_k, filters=filters, query_vector=query_vector
            )
        return self.fallback.search(query_text, top_k=top_k, filters=filters)

    def _fallback_filter_search(
        self, filters: dict | None, top_k: int
    ) -> list[VectorHit]:
        if self.fallback is None:
            return []
        return self.fallback.filter_search(filters, top_k=top_k)


__all__ = [
    "QdrantUnavailable",
    "QdrantVectorStore",
    "build_qdrant_filter",
    "has_qdrant_client",
]
