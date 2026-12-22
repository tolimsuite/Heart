from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]
PROMPT = "事务测试：雨夜上海街头，红色风衣女孩撑伞，电影感，5秒，16:9"


def _settings(base: Path) -> Settings:
    data = base / "data"
    return Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "transaction.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


def test_generation_result_save_failure_rolls_back_memory_writes(tmp_path: Path, monkeypatch) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        container = app.state.container
        orchestrator = container.orchestrator
        original = orchestrator._save_generation_task
        called = {"count": 0}

        def failing(**kwargs):
            called["count"] += 1
            raise RuntimeError("generation_task write failed")

        monkeypatch.setattr(orchestrator, "_save_generation_task", failing)
        failed = client.post("/api/v1/generation/tasks", json={"raw_prompt": PROMPT})
        assert failed.status_code == 500
        assert called["count"] == 1
        db = container.db
        for table in ("memory_write_event", "memory_item", "generation_task", "quality_evaluation"):
            count = db.fetchone(f"SELECT COUNT(*) AS n FROM {table}")["n"]
            if table == "quality_evaluation":
                # the final quality row is outside the memory/result transaction
                assert count >= 1
            else:
                assert count == 0, table
        assert db.fetchone("SELECT COUNT(*) AS n FROM vector_index")["n"] == 0

        monkeypatch.setattr(orchestrator, "_save_generation_task", original)
        succeeded = client.post("/api/v1/generation/tasks", json={"raw_prompt": PROMPT})
        assert succeeded.status_code == 200, succeeded.text
        assert db.fetchone("SELECT COUNT(*) AS n FROM memory_item")["n"] == 1
        assert db.fetchone("SELECT COUNT(*) AS n FROM memory_write_event")["n"] == 1
        assert db.fetchone("SELECT COUNT(*) AS n FROM generation_task")["n"] == 1
