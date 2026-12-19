from __future__ import annotations

import os

import pytest

from app.domain.models.vector import VectorHit


def test_default_local_container_remains_available(client) -> None:
    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["backends"]["database"]["effective"] == "sqlite"
    assert body["backends"]["vector_store"]["effective"] == "sqlite"
    assert body["backends"]["memory_backend"]["effective"] == "local"
    assert body["backends"]["object_store"]["effective"] == "local"


@pytest.mark.skipif(
    not os.getenv("MEMORY_GATEWAY_TEST_POSTGRES_URL"),
    reason="set MEMORY_GATEWAY_TEST_POSTGRES_URL to run the pgvector integration test",
)
def test_postgres_pgvector_optional_integration(tmp_path) -> None:
    pytest.importorskip("psycopg")
    from app.infrastructure.persistence.postgres import PostgresDatabase
    from app.infrastructure.vector.pgvector import PgVectorStore

    url = os.environ["MEMORY_GATEWAY_TEST_POSTGRES_URL"]
    db = PostgresDatabase(url)
    db.init_schema()
    store = PgVectorStore(db, dimensions=96)
    store.init_schema()
    item_id = "mem_v2_3_optional_integration"
    try:
        store.upsert(
            item_id,
            "pgvector 集成测试：雨夜上海红色风衣",
            {
                "tenant_id": "tenant_v2_3_test",
                "project_id": "project_v2_3_test",
                "memory_type": "project_memory",
            },
        )
        hits: list[VectorHit] = store.filter_search(
            {
                "tenant_id": "tenant_v2_3_test",
                "project_id": "project_v2_3_test",
                "memory_type": "project_memory",
                "time_range": {
                    "start": "2000-01-01T00:00:00+00:00",
                    "end": "2100-01-01T00:00:00+00:00",
                },
            },
            top_k=10,
        )
        assert any(hit.item_id == item_id for hit in hits)
        assert store.search(
            "雨夜上海 红色风衣",
            top_k=5,
            filters={
                "tenant_id": "tenant_v2_3_test",
                "project_id": "project_v2_3_test",
            },
        )
    finally:
        store.delete(item_id)
