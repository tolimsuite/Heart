from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.capabilities.media.quality.gate import QualityGate
from app.core.config.settings import Settings
from app.domain.errors import NotFoundError
from app.infrastructure.media.fingerprint import ProvenaAuditFingerprinter
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "v6.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def test_quality_gate_reads_tenant_policy_suspect_threshold() -> None:
    text = "镜头摘要：雨夜上海街头，主角撑伞走过霓虹灯，画面稳定。"
    metadata = {"segment_count": 3, "empty_ratio": 0.0, "avg_quality": 0.9}
    default = QualityGate().evaluate_decomposition(
        text=text, metadata=metadata, context={"tenant_id": "tenant_policy"}
    )
    assert default.decision == "pass"

    class TenantPolicy:
        def get_effective_config(self, name, tenant_id):
            if name == "quality" and tenant_id == "tenant_policy":
                return {"quality_suspect_threshold": 1.0}
            return {}

    gate = QualityGate(policy_engine=TenantPolicy())
    result = gate.evaluate_decomposition(
        text=text, metadata=metadata, context={"tenant_id": "tenant_policy"}
    )
    assert result.decision == "suspect"
    other = gate.evaluate_decomposition(
        text=text, metadata=metadata, context={"tenant_id": "tenant_other"}
    )
    assert other.decision == "pass"


    class ActiveTenantPolicy:
        def get_policy(self, name, tenant_id):
            return {
                "source": "tenant_db",
                "config": {
                    "quality_suspect_threshold": 0.65,
                    "quality_pass_threshold": 0.8,
                },
            }

    active_gate = QualityGate(policy_engine=ActiveTenantPolicy())
    active_result = active_gate.evaluate_decomposition(
        text=text, metadata=metadata, context={"tenant_id": "tenant_policy"}
    )
    assert active_result.decision == "suspect"


def test_memory_policy_controls_confidence_quarantine_and_ttl(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        container = client.app.state.container
        context = {
            "tenant_id": "tenant_policy",
            "user_id": "user_policy",
            "memory_type": "working_memory",
            "confidence": 0.4,
            "source_type": "document",
        }
        content = "项目设定：请记住团队采用暖橙色作为主角灯光主题，以保持系列视觉一致。"
        before = container.memory_service.write_evaluate(content, context)
        assert before.decision == "quarantine"

        container.policy_engine.activate(
            "memory",
            "tenant_policy",
            version="v6-test",
            config={
                "confidence_quarantine_threshold": 0.3,
                "ttl_days": {"working_memory": 321},
            },
            actor="v6-test",
        )
        after = container.memory_service.write_evaluate(content, context)
        assert after.decision == "accept"
        assert after.ttl_at is not None
        ttl = datetime.fromisoformat(after.ttl_at.replace("Z", "+00:00"))
        if ttl.tzinfo is None:
            ttl = ttl.replace(tzinfo=timezone.utc)
        days = (ttl - datetime.now(timezone.utc)).total_seconds() / 86400
        assert 320 < days < 322

        other = container.memory_service.write_evaluate(
            content, {**context, "tenant_id": "tenant_other"}
        )
        assert other.decision == "quarantine"


def test_storage_archive_restore_purge_and_audit(tmp_path: Path) -> None:
    with TestClient(
        create_app(_settings(tmp_path, storage_tiering_enabled=True, storage_cold_after_days=1))
    ) as client:
        db = client.app.state.container.db
        db.execute(
            "INSERT INTO task_run (id, tenant_id, user_id, task_type, status, created_at) "
            "VALUES ('task_v6_restore', 'tenant_demo', 'user_demo', 'generation', "
            "'succeeded', '2000-01-01T00:00:00+00:00')"
        )
        run = client.post(
            "/api/v1/storage/tiering/run",
            json={"dry_run": False},
        )
        assert run.status_code == 200, run.text
        assert run.json()["executed"] is True
        assert db.fetchone(
            "SELECT storage_tier FROM task_run WHERE id = 'task_v6_restore'"
        )["storage_tier"] == "cold"
        body = {"source_table": "task_run", "source_id": "task_v6_restore"}

        early_purge = client.post("/api/v1/storage/tiering/archive/purge", json=body)
        assert early_purge.status_code == 409
        restored = client.post("/api/v1/storage/tiering/restore", json=body)
        assert restored.status_code == 200, restored.text
        assert restored.json()["restored"] is True
        assert restored.json()["storage_tier"] == "hot"
        assert db.fetchone(
            "SELECT storage_tier FROM task_run WHERE id = 'task_v6_restore'"
        )["storage_tier"] == "hot"
        archive = db.fetchone(
            "SELECT status FROM storage_archive WHERE source_table = 'task_run' "
            "AND source_id = 'task_v6_restore'"
        )
        assert archive["status"] == "restored"

        purged = client.post("/api/v1/storage/tiering/archive/purge", json=body)
        assert purged.status_code == 200, purged.text
        assert purged.json()["purged"] is True
        assert db.fetchone(
            "SELECT COUNT(*) AS n FROM storage_archive WHERE source_table = 'task_run' "
            "AND source_id = 'task_v6_restore'"
        )["n"] == 0
        assert db.fetchone(
            "SELECT COUNT(*) AS n FROM task_run WHERE id = 'task_v6_restore'"
        )["n"] == 1
        actions = {
            row["action"]
            for row in db.fetchall("SELECT action FROM audit_log WHERE action LIKE 'storage.%'")
        }
        assert {"storage.tiering.restore", "storage.archive.purged"} <= actions

        forbidden = client.post(
            "/api/v1/storage/tiering/restore",
            headers={"X-Tenant-Id": "tenant_b"},
            json={**body, "tenant_id": "tenant_demo"},
        )
        assert forbidden.status_code == 403


def test_knowledge_graph_neighbors_are_bounded_and_tenant_scoped(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path, knowledge_graph_enabled=True))) as client:
        kg = client.app.state.container.knowledge_graph_service
        a = kg.upsert_entity(tenant_id="tenant_demo", name="实体A")["entity"]["id"]
        kg.upsert_entity(tenant_id="tenant_demo", name="实体B")
        kg.upsert_entity(tenant_id="tenant_demo", name="实体C")
        kg.upsert_relation(tenant_id="tenant_demo", source="实体A", target="实体B", relation_type="关联")
        kg.upsert_relation(tenant_id="tenant_demo", source="实体B", target="实体C", relation_type="关联")

        one = client.get(f"/api/v1/knowledge-graph/entities/{a}/neighbors", params={"depth": 1}).json()
        assert one["root_entity_id"] == a
        assert one["depth"] == 1
        assert one["entity_count"] == 2
        assert one["relation_count"] == 1
        two = client.get(f"/api/v1/knowledge-graph/entities/{a}/neighbors", params={"depth": 2}).json()
        assert two["entity_count"] == 3
        assert two["relation_count"] == 2
        assert two["count"] == 5

        with pytest.raises(NotFoundError):
            kg.neighbors("tenant_other", a, depth=1)
        no_access = client.get(
            f"/api/v1/knowledge-graph/entities/{a}/neighbors",
            headers={"X-Tenant-Id": "tenant_other"},
        )
        assert no_access.status_code == 404


def test_multimodal_memory_search_filters_by_modality(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path, multimodal_enabled=True))) as client:
        image_content = "镜头摘要：雨夜霓虹街头的红色风衣角色撑伞走过水洼，画面稳定。"
        text_content = "镜头摘要：雨夜霓虹街头，遇见红色风衣角色撑伞走过水洼，画面稳定。"
        image = client.post(
            "/api/v1/memory/write",
            json={
                "content": image_content,
                "memory_type": "image_memory",
                "modality": "image",
                "asset_uri": "local://img/v6.png",
                "project_id": "project_modality",
            },
        )
        assert image.status_code == 200, image.text
        assert image.json()["written"] is True
        text = client.post(
            "/api/v1/memory/write",
            json={
                "content": text_content,
                "memory_type": "project_memory",
                "modality": "text",
                "project_id": "project_modality",
            },
        )
        assert text.status_code == 200, text.text

        filtered = client.post(
            "/api/v1/memory/search",
            json={
                "query": "雨夜霓虹街头 红色风衣 角色",
                "modality": "image",
                "project_id": "project_modality",
                "top_k": 5,
            },
        ).json()
        assert filtered["count"] >= 1
        assert all(
            (item.get("metadata") or {}).get("modality") == "image"
            for item in filtered["items"]
        )
        assert any(item["memory_id"] == image.json()["memory"]["id"] for item in filtered["items"])
        none = client.post(
            "/api/v1/memory/search",
            json={"query": "雨夜霓虹街头 红色风衣", "modality": "audio", "top_k": 5},
        ).json()
        assert none["count"] == 0


def _write_synthetic_video(path: Path) -> None:
    av = pytest.importorskip("av")
    np = pytest.importorskip("numpy")
    container = av.open(str(path), "w")
    try:
        stream = container.add_stream("mpeg4", rate=10)
        stream.width = 64
        stream.height = 64
        stream.pix_fmt = "yuv420p"
        for i in range(20):
            base = (np.indices((64, 64)).sum(axis=0) + i * 7).astype("uint8")
            frame = av.VideoFrame.from_ndarray(np.stack([base, base, base], axis=-1), format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    finally:
        container.close()


def test_real_pdq_video_fingerprint_path(tmp_path: Path) -> None:
    pytest.importorskip("pdqhash")
    pytest.importorskip("PIL")
    video = tmp_path / "synthetic.mp4"
    _write_synthetic_video(video)
    settings = _settings(tmp_path, task_engine="queue")
    fingerprinter = ProvenaAuditFingerprinter(settings)
    fingerprint = fingerprinter.fingerprint(str(video), {})
    assert fingerprint.degraded is False, fingerprint.degradation_reason
    assert fingerprint.placeholder is False
    assert fingerprint.backend == "provena_audit"
    assert fingerprint.frames
    assert all(len(frame.pdq_hash) == 64 for frame in fingerprint.frames)
    assert all(not segment.placeholder for segment in fingerprint.segments)
    assert fingerprinter.compare(fingerprint, fingerprint) == 1.0
    different = fingerprint.model_copy(update={"pdq_hash": "0" * 64, "phash": "0" * 64})
    assert fingerprinter.compare(fingerprint, different) < 1.0
    missing = fingerprinter.fingerprint(str(tmp_path / "missing.mp4"), {})
    assert missing.degraded is True
    assert missing.placeholder is True
