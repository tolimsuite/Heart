from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]


def _settings(base: Path) -> Settings:
    data = base / "data"
    return Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "reconcile.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


def test_memory_vector_reconciler_repairs_missing_and_removes_stale(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        container = app.state.container
        written = container.memory_service.write(
            content="Reconcile memory: red coat in rainy Shanghai.",
            tenant_id="tenant_demo",
            user_id="user_demo",
            project_id="p_reconcile",
            source_type="manual_note",
        ).memory
        memory_id = written.id
        container.vector_store.delete(memory_id)
        container.vector_store.upsert(
            "stale_memory_vector",
            "stale vector payload",
            {"tenant_id": "tenant_demo", "user_id": "user_demo", "status": "active"},
        )
        assert container.vector_store.filter_search(
            {"tenant_id": "tenant_demo"}, top_k=50
        )
        report = container.memory_reconciler.reconcile("tenant_demo")
        assert report["rebuilt"] == 1
        assert report["removed_stale"] == 1
        assert memory_id in {hit.item_id for hit in container.vector_store.filter_search({"tenant_id": "tenant_demo"}, top_k=50)}
        assert "stale_memory_vector" not in {hit.item_id for hit in container.vector_store.filter_search({"tenant_id": "tenant_demo"}, top_k=50)}
        second = container.memory_reconciler.reconcile("tenant_demo")
        assert second["rebuilt"] == 0 and second["removed_stale"] == 0
        client.get("/health")  # keep TestClient lifecycle active
