from __future__ import annotations

import json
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
        db_path=data / "lifecycle.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        storage_tiering_enabled=True,
        storage_cold_after_days=1,
    )


def test_tiering_externalizes_payload_to_object_store_compacts_hot_row_and_restores(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        container = app.state.container
        db = container.db
        db.execute(
            "INSERT INTO task_run (id, tenant_id, user_id, task_type, status, created_at, input_json, output_json) "
            "VALUES ('task_lifecycle', 'tenant_demo', 'user_demo', 'generation', 'succeeded', "
            "'2000-01-01T00:00:00+00:00', ?, ?)",
            (json.dumps({"trace_id": "trace_old"}), json.dumps({"content": "large archived output"})),
        )
        run = client.post("/api/v1/storage/tiering/run", json={"dry_run": False})
        assert run.status_code == 200, run.text
        assert run.json()["executed"] is True
        hot = db.fetchone("SELECT input_json, output_json, storage_tier FROM task_run WHERE id = 'task_lifecycle'")
        assert hot["storage_tier"] == "cold"
        assert hot["input_json"] == "{}" and hot["output_json"] == "{}"
        archive = db.fetchone("SELECT * FROM storage_archive WHERE source_id = 'task_lifecycle'")
        assert archive["archive_uri"].startswith("local://archive/")
        assert archive["archived_json"] == "{}"
        assert container.object_store.exists(archive["archive_uri"]) is True
        raw = json.loads(container.object_store.read_bytes(archive["archive_uri"]).decode("utf-8"))
        assert raw["input_json"] == json.dumps({"trace_id": "trace_old"})
        assert "large archived output" in raw["output_json"]

        restored = client.post(
            "/api/v1/storage/tiering/restore",
            json={"source_table": "task_run", "source_id": "task_lifecycle"},
        )
        assert restored.status_code == 200, restored.text
        hot = db.fetchone("SELECT input_json, output_json, storage_tier FROM task_run WHERE id = 'task_lifecycle'")
        assert hot["storage_tier"] == "hot"
        assert json.loads(hot["input_json"]) == {"trace_id": "trace_old"}
        assert json.loads(hot["output_json"]) == {"content": "large archived output"}
