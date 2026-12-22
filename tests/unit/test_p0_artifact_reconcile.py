from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app
from app.domain.ids import iso_now


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides):
    data = tmp_path / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "object-reconcile.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        model_routing_enabled=True,
    )
    values.update(overrides)
    return Settings(**values)


def _insert_artifact(db, *, artifact_id: str, uri: str, sha: str | None, size: int) -> None:
    db.execute(
        "INSERT INTO artifact (id, tenant_id, task_id, artifact_type, uri, sha256, "
        "size_bytes, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, '{}', ?)",
        (artifact_id, "tenant_demo", "task_reconcile", "video", uri, sha, size, iso_now()),
    )


def test_artifact_reconciler_detects_missing_and_mismatched_objects(tmp_path: Path) -> None:
    settings = _settings(tmp_path, scheduler_enabled=True)
    app = create_app(settings)
    container = app.state.container
    jobs = container.scheduler_service.list_jobs()
    assert any(job["job_type"] == "storage.object_reconcile" for job in jobs)

    good_uri = container.object_store.put_bytes("artifacts/good.bin", b"good-bytes")
    wrong_uri = container.object_store.put_bytes("artifacts/wrong.bin", b"actual-bytes")
    _insert_artifact(
        container.db,
        artifact_id="art_good",
        uri=good_uri,
        sha=hashlib.sha256(b"good-bytes").hexdigest(),
        size=len(b"good-bytes"),
    )
    _insert_artifact(
        container.db, artifact_id="art_wrong", uri=wrong_uri, sha="0" * 64, size=1
    )
    _insert_artifact(
        container.db,
        artifact_id="art_missing",
        uri="local://artifacts/missing.bin",
        sha="1" * 64,
        size=12,
    )
    _insert_artifact(
        container.db,
        artifact_id="art_external",
        uri="https://cdn.example.test/poster.png",
        sha="2" * 64,
        size=0,
    )

    with TestClient(app) as client:
        first = client.post("/api/v1/admin/storage/reconcile-artifacts", json={})
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["checked"] == 3
        assert body["existing"] == 2
        assert body["missing"] == 1
        assert body["missing_artifact_ids"] == ["art_missing"]
        assert body["metadata_mismatch"] == 1
        assert body["metadata_mismatch_ids"] == ["art_wrong"]
        assert body["repaired_metadata"] == 0
        assert body["ignored_external"] == 1
        assert body["consistent"] is False

        second = client.post(
            "/api/v1/admin/storage/reconcile-artifacts", json={"repair_metadata": True}
        )
        assert second.status_code == 200, second.text
        repaired = second.json()
        assert repaired["repaired_metadata"] == 1
        assert repaired["repaired_artifact_ids"] == ["art_wrong"]
        assert repaired["missing"] == 1
        row = container.db.fetchone(
            "SELECT sha256, size_bytes FROM artifact WHERE id = 'art_wrong'"
        )
        assert row["sha256"] == hashlib.sha256(b"actual-bytes").hexdigest()
        assert row["size_bytes"] == len(b"actual-bytes")

        # Drift is not hidden: the missing object keeps the report inconsistent
        # until it is restored; a metadata repair is separately audited.
        third = client.post("/api/v1/admin/storage/reconcile-artifacts", json={})
        assert third.status_code == 200
        final = third.json()
        assert final["metadata_mismatch"] == 0
        assert final["missing"] == 1
        assert final["consistent"] is False

        actions = [
            item["action"]
            for item in container.db.fetchall(
                "SELECT action FROM audit_log WHERE action LIKE 'storage.object_reconcile.%'"
            )
        ]
        assert "storage.object_reconcile.completed" in actions
        assert "storage.object_reconcile.metadata_repaired" in actions


def test_artifact_reconciler_reports_clean_state(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings)
    container = app.state.container
    payload = b"clean-artifact"
    uri = container.object_store.put_bytes("artifacts/clean.bin", payload)
    _insert_artifact(
        container.db,
        artifact_id="art_clean",
        uri=uri,
        sha=hashlib.sha256(payload).hexdigest(),
        size=len(payload),
    )
    result = container.artifact_object_reconciler.reconcile(
        "tenant_demo", requested_by="unit-test"
    )
    assert result["checked"] == 1
    assert result["existing"] == 1
    assert result["missing"] == 0
    assert result["metadata_mismatch"] == 0
    assert result["consistent"] is True
