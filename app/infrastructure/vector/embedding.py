from __future__ import annotations

from typing import Any, Callable

import httpx

from app.core.observability.tracing import outgoing_trace_headers
from app.domain.models.vector import VectorHit
from app.domain.ports.vector import VectorStore


DEFAULT_DOUBAO_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"


class EmbeddingUnavailable(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class DoubaoEmbeddingClient:
    """OpenAI-compatible /embeddings call used by both media and memory vectors."""

    def __init__(self, settings: Any, *, client: Any | None = None) -> None:
        self.settings = settings
        self._client = client

    def embed(self, text: str) -> list[float]:
        cleaned = str(text or "").strip()
        if not cleaned:
            raise EmbeddingUnavailable("empty_embedding_text")
        api_key = getattr(self.settings, "doubao_api_key", None)
        model = getattr(self.settings, "doubao_embedding_model", None)
        if not api_key:
            raise EmbeddingUnavailable("missing_credentials:doubao_embedding")
        if not model:
            raise EmbeddingUnavailable("missing_model:doubao_embedding")
        base_url = str(
            getattr(self.settings, "doubao_base_url", None) or DEFAULT_DOUBAO_BASE_URL
        ).rstrip("/")
        timeout_seconds = max(
            1, int(getattr(self.settings, "provider_timeout_ms", 30_000) or 30_000)
        ) / 1000.0
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            **outgoing_trace_headers(),
        }
        payload = {"model": str(model), "input": cleaned}
        try:
            if self._client is not None:
                response = self._client.post(
                    f"{base_url}/embeddings",
                    headers=headers,
                    json=payload,
                    timeout=timeout_seconds,
                )
            else:
                with httpx.Client(timeout=timeout_seconds) as client:
                    response = client.post(
                        f"{base_url}/embeddings",
                        headers=headers,
                        json=payload,
                        timeout=timeout_seconds,
                    )
        except httpx.TimeoutException as exc:
            raise EmbeddingUnavailable("doubao_embedding_timeout") from exc
        except httpx.HTTPError as exc:
            raise EmbeddingUnavailable(
                f"doubao_embedding_http_error:{type(exc).__name__}"
            ) from exc
        if response.status_code >= 400:
            raise EmbeddingUnavailable(
                f"doubao_embedding_http_status:{response.status_code}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise EmbeddingUnavailable("doubao_embedding_invalid_json") from exc
        rows = data.get("data") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            raise EmbeddingUnavailable("doubao_embedding_missing_data")
        raw_vector = rows[0].get("embedding")
        if not isinstance(raw_vector, list) or not raw_vector:
            raise EmbeddingUnavailable("doubao_embedding_empty_vector")
        try:
            vector = [float(value) for value in raw_vector]
        except (TypeError, ValueError) as exc:
            raise EmbeddingUnavailable("doubao_embedding_invalid_vector") from exc
        expected_dimensions = int(getattr(self.settings, "vector_dimensions", 0) or 0)
        if expected_dimensions and len(vector) != expected_dimensions:
            raise EmbeddingUnavailable(
                f"embedding_dimension_mismatch:{len(vector)}!={expected_dimensions}"
            )
        return vector


class RemoteEmbeddingVectorStore(VectorStore):
    """Vector store that uses one real embedding space for writes and queries."""

    def __init__(
        self,
        delegate: VectorStore,
        embedder: Callable[[str], list[float]],
        *,
        backend: str = "doubao",
    ) -> None:
        self.delegate = delegate
        self._embedder = embedder
        self.backend = backend
        self.degraded = False
        self.last_error: str | None = None

    def embed(self, text: str) -> list[float]:
        try:
            return list(self._embedder(text))
        except Exception as exc:
            self.degraded = True
            self.last_error = type(exc).__name__
            raise

    def upsert(
        self,
        item_id: str,
        text: str,
        metadata: dict[str, Any] | None = None,
        vector: list[float] | None = None,
    ) -> None:
        values = list(vector) if vector is not None else self.embed(text)
        self.delegate.upsert(item_id, text, metadata, vector=values)

    def search(
        self,
        query_text: str,
        top_k: int = 10,
        filters: dict[str, Any] | None = None,
        query_vector: list[float] | None = None,
    ) -> list[VectorHit]:
        values = (
            list(query_vector) if query_vector is not None else self.embed(query_text)
        )
        return self.delegate.search(
            query_text, top_k=top_k, filters=filters, query_vector=values
        )

    def filter_search(
        self, filters: dict[str, Any] | None = None, top_k: int = 100
    ) -> list[VectorHit]:
        return self.delegate.filter_search(filters=filters, top_k=top_k)

    def delete(self, item_id: str) -> None:
        self.delegate.delete(item_id)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.delegate, name)


def build_embedding_vector_store(
    vector_store: VectorStore, settings: Any, *, client: Any | None = None
) -> VectorStore:
    backend = str(getattr(settings, "embedding_backend", "mock") or "mock").strip().casefold()
    if backend != "doubao":
        return vector_store
    if not getattr(settings, "doubao_api_key", None) or not getattr(
        settings, "doubao_embedding_model", None
    ):
        return vector_store
    client_embed = DoubaoEmbeddingClient(settings, client=client).embed
    return RemoteEmbeddingVectorStore(vector_store, client_embed, backend=backend)


__all__ = [
    "DoubaoEmbeddingClient",
    "EmbeddingUnavailable",
    "RemoteEmbeddingVectorStore",
    "build_embedding_vector_store",
]
