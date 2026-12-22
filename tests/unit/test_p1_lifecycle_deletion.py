from __future__ import annotations

from pathlib import Path

from app.core.config.settings import Settings
from app.core.container import build_container
from app.domain.ids import iso_now


ROOT = Path(__file__).resolve().parents[2]


def _settings(base: Path) -> Settings:
    data = base / "data"
    return Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "delete.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        storage_tiering_enabled=True,
        deletion_request_enabled=True,
    )


def test_hard_deletion_removes_artifact_bytes_and_archived_objects(tmp_path: Path) -> None:
    container = build_container(_settings(tmp_path))
    db = container.db
    task_id = "task_delete_objects"
    db.execute(
        "INSERT INTO task_run (id, tenant_id, user_id, task_type, status, created_at) "
        "VALUES (?, 'tenant_demo', 'user_demo', 'generation', 'succeeded', ?)",
        (task_id, iso_now()),
    )
    artifact_uri = container.object_store.put_bytes("artifacts/demo.bin", b"artifact-secret-bytes")
    db.execute(
        "INSERT INTO artifact (id, tenant_id, task_id, artifact_type, uri, created_at) "
        "VALUES ('art_del_1', 'tenant_demo', ?, 'video', ?, ?)",
        (task_id, artifact_uri, iso_now()),
    )
    archive_uri = container.object_store.put_bytes(
        f"archive/tenant_demo/task_run/{task_id}.json",
        b'{"id":"task_delete_objects","secret":"archive-secret"}',
    )
    db.execute(
        "INSERT INTO storage_archive (id, tenant_id, source_table, source_id, archived_json, archive_uri, status, archived_at) "
        "VALUES ('arch_del_1', 'tenant_demo', 'task_run', ?, '{}', ?, 'cold', ?)",
        (task_id, archive_uri, iso_now()),
    )
    assert container.object_store.exists(artifact_uri) is True
    assert container.object_store.exists(archive_uri) is True

    result = container.compliance_service.create_deletion_request(
        tenant_id="tenant_demo",
        requested_by="admin_demo",
        scope={"task_id": task_id},
        mode="hard",
        reason="unit deletion proof",
    )
    counts = result["result"]["counts"]
    assert counts["artifact_objects_deleted"] == 1
    assert counts["archived_objects_deleted"] == 1
    assert container.object_store.exists(artifact_uri) is False
    assert container.object_store.exists(archive_uri) is False
    assert db.fetchone("SELECT COUNT(*) AS n FROM artifact WHERE task_id = ?", (task_id,))["n"] == 0
    assert db.fetchone("SELECT COUNT(*) AS n FROM storage_archive WHERE source_id = ?", (task_id,))["n"] == 0

def test_hard_deletion_records_object_failures_and_retry_completes(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from app.core.main import create_app

    app = create_app(_settings(tmp_path / "retry"))
    with TestClient(app) as client:
        container = app.state.container
        db = container.db
        task_id = "task_delete_retry"
        db.execute(
            "INSERT INTO task_run (id, tenant_id, user_id, task_type, status, created_at) "
            "VALUES (?, 'tenant_demo', 'user_demo', 'generation', 'succeeded', ?)",
            (task_id, iso_now()),
        )
        uri = container.object_store.put_bytes("artifacts/retry.bin", b"retry-bytes")
        db.execute(
            "INSERT INTO artifact (id, tenant_id, task_id, artifact_type, uri, created_at) "
            "VALUES ('art_retry_1', 'tenant_demo', ?, 'video', ?, ?)",
            (task_id, uri, iso_now()),
        )
        original_delete = container.object_store.delete
        attempts = {"n": 0}

        def flaky_delete(target: str) -> bool:
            if target == uri and attempts["n"] == 0:
                attempts["n"] += 1
                raise RuntimeError("object store unavailable")
            return original_delete(target)

        container.object_store.delete = flaky_delete
        made = client.post(
            "/api/v1/compliance/deletion-requests",
            json={"task_id": task_id, "mode": "hard", "reason": "retry proof"},
        )
        assert made.status_code == 200, made.text
        body = made.json()
        assert body["status"] == "partial_failed"
        assert body["result"]["proof"]["object_failures"] == 1
        assert body["result"]["object_delete_failures"][0]["uri"] == uri
        assert container.object_store.exists(uri) is True

        retried = client.post(
            f"/api/v1/compliance/deletion-requests/{body['id']}/retry"
        )
        assert retried.status_code == 200, retried.text
        done = retried.json()
        assert done["status"] == "completed"
        assert done["result"]["object_delete_failures"] == []
        assert done["result"]["proof"]["object_failures"] == 0
        assert done["result"]["counts"]["retried_objects_deleted"] == 1
        assert container.object_store.exists(uri) is False
        audits = db.fetchall(
            "SELECT action FROM audit_log WHERE action = 'compliance.deletion.retried'"
        )
        assert audits
