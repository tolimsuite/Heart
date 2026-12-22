from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config.settings import Settings
from app.infrastructure.persistence.database import Database
from app.infrastructure.persistence.factory import build_database
from app.infrastructure.persistence.postgres import PostgresUnavailable
from app.infrastructure.status import DegradationTracker
from app.infrastructure.storage.object_store import build_object_store
from app.infrastructure.vector.factory import build_vector_store


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def test_production_database_connection_failure_does_not_fall_back(tmp_path, monkeypatch) -> None:
    import app.infrastructure.persistence.factory as factory

    def broken(*args, **kwargs):
        raise PostgresUnavailable("offline")

    monkeypatch.setattr(factory, "PostgresDatabase", broken)
    tracker = DegradationTracker()
    settings = _settings(
        tmp_path / "prod",
        profile="production",
        db_url="postgresql://user:pass@db.example/heart",
    )
    with pytest.raises(RuntimeError, match="production database unavailable"):
        build_database(settings, tracker)
    assert not settings.db_path.exists()
    assert tracker.get("database").effective == "unavailable"

    local_tracker = DegradationTracker()
    local = build_database(_settings(tmp_path / "local", db_url="postgresql://db.example/heart"), local_tracker)
    assert isinstance(local, Database)
    assert local_tracker.get("database").effective == "sqlite"


def test_production_object_store_failure_does_not_fall_back(tmp_path) -> None:
    settings = _settings(tmp_path, profile="production", object_store="s3")
    with pytest.raises(RuntimeError, match="production object store unavailable"):
        build_object_store(settings, tracker=DegradationTracker())
    local = build_object_store(_settings(tmp_path / "local", object_store="s3"))
    assert local.scheme == "local://"


def test_production_vector_backend_mismatch_fails_closed(tmp_path) -> None:
    settings = _settings(tmp_path, profile="production", vector_backend="pgvector")
    db = Database(settings.db_path)
    db.init_schema()
    with pytest.raises(RuntimeError, match="production vector store unavailable"):
        build_vector_store(settings, db, DegradationTracker())
    local_tracker = DegradationTracker()
    local = build_vector_store(_settings(tmp_path / "local", vector_backend="pgvector"), db, local_tracker)
    assert local is not None
    assert local_tracker.get("vector_store").effective == "sqlite"


def test_readiness_reports_degraded_critical_vector_backend(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from app.core.main import create_app

    settings = _settings(
        tmp_path / "ready",
        vector_backend="pgvector",
    )
    with TestClient(create_app(settings)) as client:
        ready = client.get("/health/ready")
        assert ready.status_code == 503
        body = ready.json()
        assert body["status"] == "not_ready"
        assert "vector_store" in body["blockers"]
    healthy = _settings(tmp_path / "healthy")
    with TestClient(create_app(healthy)) as client:
        response = client.get("/health/ready")
        assert response.status_code == 200
        assert response.json()["status"] == "ready"


def test_readiness_actively_probes_database_and_recovers(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient
    from app.core.main import create_app

    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        assert client.get("/health/ready").status_code == 200
        db = app.state.container.db
        original = db.fetchone

        def broken(*args, **kwargs):
            raise RuntimeError("database offline")

        monkeypatch.setattr(db, "fetchone", broken)
        failed = client.get("/health/ready")
        assert failed.status_code == 503
        payload = failed.json()
        assert "database" in payload["blockers"]
        assert payload["components"]["database"]["live"] is False
        monkeypatch.setattr(db, "fetchone", original)
        recovered = client.get("/health/ready")
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["blockers"] == []


def test_readiness_reports_live_object_store_failure(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient
    from app.core.main import create_app
    from app.infrastructure.storage.object_store import ObjectStoreUnavailable

    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        assert client.get("/health/ready").status_code == 200
        store = app.state.container.object_store

        def broken() -> bool:
            raise ObjectStoreUnavailable("object_store_offline")

        monkeypatch.setattr(store, "healthcheck", broken)
        response = client.get("/health/ready")
        assert response.status_code == 503
        payload = response.json()
        assert payload["blockers"] == ["object_store"]
        assert payload["components"]["object_store"]["live"] is False
        assert payload["components"]["object_store"]["live_reason"] == "object_store_probe_failed:object_store_offline"
