from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.infrastructure.persistence.migrations import (
    apply_postgres_migrations,
    list_migration_files,
)
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]
POSTGRES_URL = os.getenv("MEMORY_GATEWAY_TEST_POSTGRES_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="set MEMORY_GATEWAY_TEST_POSTGRES_URL to run the real PostgreSQL/pgvector readiness tests",
)


def test_postgres_migration_runner_records_all_versions_and_is_idempotent() -> None:
    psycopg = pytest.importorskip("psycopg")
    files = list_migration_files()
    expected = {path.stem for path in files}
    first = apply_postgres_migrations(POSTGRES_URL)
    assert set(first.applied).isdisjoint(first.skipped)
    assert set(first.applied) | set(first.skipped) == expected

    second = apply_postgres_migrations(POSTGRES_URL)
    assert second.applied == ()
    assert set(second.skipped) == expected

    with psycopg.connect(POSTGRES_URL) as conn:
        recorded = {row[0] for row in conn.execute("SELECT version FROM schema_migration").fetchall()}
        assert expected <= recorded
        assert conn.execute("SELECT to_regclass('idempotency_record')").fetchone()[0] is not None
        assert conn.execute("SELECT to_regclass('task_queue_job')").fetchone()[0] is not None
        vector_type = conn.execute(
            "SELECT udt_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'vector_index' "
            "AND column_name = 'embedding'"
        ).fetchone()
        assert vector_type is not None and vector_type[0] == "vector"


def test_postgres_pgvector_backend_runs_gateway_main_flow(tmp_path: Path) -> None:
    pytest.importorskip("psycopg")
    apply_postgres_migrations(POSTGRES_URL)
    suffix = uuid.uuid4().hex[:12]
    tenant = f"tenant_pg_ready_{suffix}"
    user = f"user_pg_ready_{suffix}"
    project = f"project_pg_ready_{suffix}"
    canvas = f"canvas_pg_ready_{suffix}"
    settings = Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "unused.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        db_url=POSTGRES_URL,
        vector_backend="pgvector",
        default_tenant_id=tenant,
        default_user_id=user,
    )
    with TestClient(create_app(settings)) as client:
        health = client.get("/health")
        assert health.status_code == 200
        body = health.json()
        assert body["degraded"] is False
        assert body["backends"]["database"]["effective"] == "postgresql"
        assert body["backends"]["vector_store"]["effective"] == "pgvector"

        memory = client.post(
            "/api/v1/memory/write",
            json={
                "tenant_id": tenant,
                "user_id": user,
                "project_id": project,
                "canvas_id": canvas,
                "content": f"PG 集成验收记忆 {suffix}：红色风衣女孩，雨夜上海霓虹",
                "source_type": "document",
            },
        )
        assert memory.status_code == 200, memory.text
        assert memory.json()["written"] is True

        search = client.post(
            "/api/v1/memory/search",
            json={
                "tenant_id": tenant,
                "user_id": user,
                "project_id": project,
                "canvas_id": canvas,
                "query": "红色风衣女孩 雨夜上海",
                "top_k": 5,
            },
        )
        assert search.status_code == 200, search.text
        assert search.json()["count"] >= 1

        generation = client.post(
            "/api/v1/generation/tasks",
            json={
                "tenant_id": tenant,
                "user_id": user,
                "project_id": project,
                "canvas_id": canvas,
                "raw_prompt": "雨夜上海街头，红色风衣女孩撑伞，电影感，5秒，16:9",
            },
        )
        assert generation.status_code == 200, generation.text
        assert generation.json()["status"] == "succeeded"

        video = client.post(
            "/api/v1/videos",
            json={
                "tenant_id": tenant,
                "user_id": user,
                "uri": f"mock://videos/pg-ready-{suffix}.mp4",
                "filename": "pg-ready.mp4",
                "metadata": {"duration_ms": 12000, "width": 1280, "height": 720},
            },
        )
        assert video.status_code == 200, video.text
        decompose = client.post(
            "/api/v1/decompose-tasks",
            json={
                "tenant_id": tenant,
                "user_id": user,
                "video_id": video.json()["video_id"],
                "options": {"project_id": project, "canvas_id": canvas},
            },
        )
        assert decompose.status_code == 200, decompose.text
        assert decompose.json()["status"] == "succeeded"
