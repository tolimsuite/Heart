from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.core.config.settings import Settings
from app.infrastructure.vector.embedding import (
    DoubaoEmbeddingClient,
    EmbeddingUnavailable,
    RemoteEmbeddingVectorStore,
    build_embedding_vector_store,
)
from app.infrastructure.vector.store import JsonVectorStore


def _embed(text: str) -> list[float]:
    return {
        "apple": [1.0, 0.0, 0.0, 0.0],
        "banana": [0.0, 1.0, 0.0, 0.0],
        "查询": [0.0, 0.0, 1.0, 0.0],
    }.get(text, [0.0, 0.0, 0.0, 1.0])


def test_remote_embedding_vector_store_uses_same_vector_for_upsert_and_search(tmp_path: Path) -> None:
    delegate = JsonVectorStore(tmp_path / "vectors.json", dimensions=4)
    store = RemoteEmbeddingVectorStore(delegate, _embed)
    store.upsert("a", "apple", {"tenant_id": "t1"})
    store.upsert("b", "banana", {"tenant_id": "t1"})
    stored = delegate._items["a"]["vector"]
    assert stored == [1.0, 0.0, 0.0, 0.0]
    hits = store.search("apple", top_k=2, filters={"tenant_id": "t1"})
    assert hits[0].item_id == "a"
    assert hits[0].score == 1.0
    # The local hash embedding would not place these texts at the same vector.
    assert delegate.embed("apple") != stored
    store.upsert("c", "apple-again", {}, vector=[0.0, 1.0, 0.0, 0.0])
    assert delegate._items["c"]["vector"] == [0.0, 1.0, 0.0, 0.0]


def test_remote_embedding_store_delegates_other_operations(tmp_path: Path) -> None:
    delegate = JsonVectorStore(tmp_path / "vectors.json", dimensions=4)
    store = RemoteEmbeddingVectorStore(delegate, _embed)
    store.upsert("a", "apple", {"tenant_id": "t1"})
    assert [hit.item_id for hit in store.filter_search({"tenant_id": "t1"})] == ["a"]
    store.delete("a")
    assert delegate._items == {}


def _settings(tmp_path: Path, **overrides) -> Settings:
    root = Path(__file__).resolve().parents[2]
    values = dict(
        base_dir=root,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=root / "configs" / "harness",
        vector_dimensions=4,
        doubao_api_key="unit-key",
        doubao_embedding_model="embedding-test",
        embedding_backend="doubao",
    )
    values.update(overrides)
    return Settings(**values)


def test_doubao_embedding_client_posts_embeddings_and_validates_dimensions(tmp_path: Path) -> None:
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["json"] = __import__("json").loads(request.content)
        return httpx.Response(200, json={"data": [{"embedding": [0.5, 0.5, 0.0, 0.0]}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    settings = _settings(tmp_path)
    vector = DoubaoEmbeddingClient(settings, client=client).embed("雨夜")
    client.close()
    assert vector == [0.5, 0.5, 0.0, 0.0]
    assert captured["path"] == "/api/v3/embeddings"
    assert captured["json"] == {"model": "embedding-test", "input": "雨夜"}

    def wrong_dimension(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2]}]})

    client = httpx.Client(transport=httpx.MockTransport(wrong_dimension))
    with pytest.raises(EmbeddingUnavailable, match="embedding_dimension_mismatch"):
        DoubaoEmbeddingClient(settings, client=client).embed("雨夜")
    client.close()


def test_embedding_vector_store_is_wrapped_only_when_real_embeddings_configured(tmp_path: Path) -> None:
    delegate = JsonVectorStore(tmp_path / "vectors.json", dimensions=4)
    wrapped = build_embedding_vector_store(delegate, _settings(tmp_path))
    assert isinstance(wrapped, RemoteEmbeddingVectorStore)
    missing = build_embedding_vector_store(
        delegate, _settings(tmp_path, doubao_api_key=None)
    )
    assert missing is delegate
    mocked = build_embedding_vector_store(
        delegate, _settings(tmp_path, embedding_backend="mock")
    )
    assert mocked is delegate
