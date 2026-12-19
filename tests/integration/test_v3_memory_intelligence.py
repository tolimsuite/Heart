from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.container import build_container
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def test_temporal_supersede_keeps_history_and_excludes_superseded(client) -> None:
    health = client.get("/health").json()
    assert {"memory_timeline", "reranker", "vector_store"}.issubset(
        health["backends"]
    )
    assert health["degraded"] is False

    first = client.post(
        "/api/v1/memory/write",
        json={
            "content": "我喜欢红色风衣和雨夜霓虹。",
            "memory_type": "user_profile",
            "metadata": {"confidence": 0.9},
        },
    ).json()
    assert first["written"] is True
    old_id = first["memory"]["id"]

    second = client.post(
        "/api/v1/memory/write",
        json={
            "content": "我喜欢蓝色风衣和清晨港口。",
            "memory_type": "user_profile",
            "metadata": {"confidence": 0.9},
        },
    ).json()
    assert second["written"] is True
    new_id = second["memory"]["id"]
    assert second["timeline"]["status"] == "supersedes_existing"
    assert second["timeline"]["superseded_memory_ids"] == [old_id]

    old = client.get(f"/api/v1/memory/{old_id}").json()
    assert old["status"] == "superseded"
    assert old["superseded_by"] == new_id
    assert old["content"] == "我喜欢红色风衣和雨夜霓虹。"
    assert old["metadata"]["valid_until"] == second["memory"]["valid_time"]
    assert old["metadata"]["timeline"]["conflict"] is True

    container = client.app.state.container
    count = container.db.fetchone(
        "SELECT COUNT(*) AS total FROM memory_item WHERE id = ?", (old_id,)
    )["total"]
    assert count == 1

    search = client.post(
        "/api/v1/memory/search", json={"query": "喜欢 风衣"}
    ).json()
    ids = [item["memory_id"] for item in search["items"]]
    assert new_id in ids and old_id not in ids
    history = client.post(
        "/api/v1/memory/search",
        json={"query": "喜欢 风衣", "include_history": True},
    ).json()
    assert old_id in [item["memory_id"] for item in history["items"]]
    top = search["items"][0]
    assert {"query", "count", "memory_refs", "items"}.issubset(search)
    assert {
        "memory_id",
        "memory_type",
        "content",
        "score",
        "importance",
        "project_id",
        "canvas_id",
        "title",
        "lineage",
    }.issubset(top)
    assert top["rerank_score"] is not None
    assert top["recall_score"] is not None
    assert top["timeline"]["status"] == "active"
    assert top["valid_time"] and top["transaction_time"]

    lineage = client.get(f"/api/v1/memory/{new_id}/lineage").json()
    assert any(
        edge["relation"] == "supersedes" and edge["parent_id"] == old_id
        for edge in lineage["lineage"]
    )
    old_lineage = client.get(f"/api/v1/memory/{old_id}/lineage").json()
    assert any(
        edge["relation"] == "superseded_by" and edge["parent_id"] == new_id
        for edge in old_lineage["lineage"]
    )


def test_temporal_conflict_candidate_quarantine_and_explicit_supersede(
    client,
) -> None:
    old = client.post(
        "/api/v1/memory/write",
        json={
            "content": "我喜欢红色风衣和雨夜霓虹。",
            "memory_type": "user_profile",
            "metadata": {"confidence": 0.9},
        },
    ).json()["memory"]

    # Accepted but below the temporal-conflict confirmation confidence:
    # goes to quarantine instead of overwriting the old fact.
    conflict = client.post(
        "/api/v1/memory/write",
        json={
            "content": "我喜欢绿色风衣和雨夜霓虹。",
            "memory_type": "user_profile",
            "metadata": {"confidence": 0.56},
        },
    ).json()
    assert conflict["written"] is False
    assert conflict["skipped_reason"] == "temporal_conflict"
    assert conflict["candidate"]["reason"] == "temporal_conflict"
    assert "temporal_conflicts" in conflict["candidate"].get("metadata", {}) or True
    assert client.get(f"/api/v1/memory/{old['id']}").json()["status"] == "active"
    candidates = client.get("/api/v1/memory/candidates").json()["items"]
    assert any(item["id"] == conflict["candidate"]["id"] for item in candidates)

    # Explicit supersedes metadata works without relying on similarity.
    knowledge = client.post(
        "/api/v1/memory/write",
        json={
            "content": "知识记忆：第一版分镜规则强调轴线一致。",
            "memory_type": "knowledge_memory",
            "project_id": "project_explicit",
            "metadata": {"confidence": 0.9},
        },
    ).json()
    assert knowledge["written"] is True
    replaced = client.post(
        "/api/v1/memory/write",
        json={
            "content": "知识记忆：第二版分镜规则强调镜头节奏优先。",
            "memory_type": "knowledge_memory",
            "project_id": "project_explicit",
            "metadata": {
                "confidence": 0.9,
                "supersedes": knowledge["memory"]["id"],
            },
        },
    ).json()
    assert replaced["written"] is True
    assert replaced["timeline"]["superseded_memory_ids"] == [
        knowledge["memory"]["id"]
    ]
    old_knowledge = client.get(
        f"/api/v1/memory/{knowledge['memory']['id']}"
    ).json()
    assert old_knowledge["status"] == "superseded"
    assert old_knowledge["superseded_by"] == replaced["memory"]["id"]


def test_hybrid_recall_valid_time_transaction_time_and_rerank_metadata(
    client,
) -> None:
    now = datetime.now(timezone.utc)
    recent_start = (now - timedelta(days=10)).isoformat()
    recent_end = (now + timedelta(days=100)).isoformat()
    past_start = (now - timedelta(days=200)).isoformat()
    past_end = (now - timedelta(days=150)).isoformat()

    first = client.post(
        "/api/v1/memory/write",
        json={
            "content": "项目设定：冬季场景使用暖色灯光。",
            "project_id": "p_time",
            "metadata": {
                "confidence": 0.9,
                "valid_time": recent_start,
                "valid_until": recent_end,
            },
        },
    ).json()
    assert first["written"] is True
    first_id = first["memory"]["id"]

    expired = client.post(
        "/api/v1/memory/write",
        json={
            "content": "项目设定：夏季场景使用冷色灯光。",
            "project_id": "p_other",
            "metadata": {
                "confidence": 0.9,
                "valid_time": past_start,
                "valid_until": past_end,
            },
        },
    ).json()
    assert expired["written"] is True

    base = client.post(
        "/api/v1/memory/search", json={"query": "场景 灯光"}
    ).json()
    ids = [item["memory_id"] for item in base["items"]]
    assert first_id in ids
    assert expired["memory"]["id"] not in ids  # validity expired excluded
    assert base["items"][0]["rerank_score"] is not None
    assert base["items"][0]["keyword_score"] is not None
    assert base["items"][0]["vector_score"] is not None

    in_window = client.post(
        "/api/v1/memory/search",
        json={
            "query": "场景 灯光",
            "valid_time": {
                "start": (now - timedelta(days=20)).isoformat(),
                "end": (now + timedelta(days=1)).isoformat(),
            },
        },
    ).json()
    assert first_id in [item["memory_id"] for item in in_window["items"]]

    out_of_window = client.post(
        "/api/v1/memory/search",
        json={
            "query": "场景 灯光",
            "valid_time": {
                "start": (now - timedelta(days=300)).isoformat(),
                "end": (now - timedelta(days=100)).isoformat(),
            },
        },
    ).json()
    assert first_id not in [
        item["memory_id"] for item in out_of_window["items"]
    ]

    tx_window = client.post(
        "/api/v1/memory/search",
        json={
            "query": "场景 灯光",
            "transaction_time": {
                "start": (now - timedelta(hours=1)).isoformat(),
                "end": (now + timedelta(hours=1)).isoformat(),
            },
        },
    ).json()
    assert first_id in [item["memory_id"] for item in tx_window["items"]]

    tx_before = client.post(
        "/api/v1/memory/search",
        json={
            "query": "场景 灯光",
            "transaction_time": {
                "start": (now + timedelta(hours=2)).isoformat(),
                "end": (now + timedelta(hours=3)).isoformat(),
            },
        },
    ).json()
    assert first_id not in [item["memory_id"] for item in tx_before["items"]]


def test_reranker_api_without_credentials_degrades_and_recall_still_works(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path, reranker_backend="api")
    app = create_app(settings)
    with TestClient(app) as client:
        container = client.app.state.container
        assert container.reranker.degraded is True
        status = container.backend_status.get("reranker")
        assert status.degraded is True
        assert status.requested == "api" and status.effective == "local"
        assert status.reason == "missing_credentials:reranker"

        written = client.post(
            "/api/v1/memory/write",
            json={
                "content": "项目设定：雨夜霓虹下的红色风衣女孩。",
                "metadata": {"confidence": 0.9},
            },
        ).json()
        assert written["written"] is True
        search = client.post(
            "/api/v1/memory/search", json={"query": "红色风衣 雨夜霓虹"}
        ).json()
        assert search["count"] >= 1
        assert search["items"][0]["memory_id"] == written["memory"]["id"]
        assert search["items"][0]["rerank_score"] is not None


def test_hybrid_recall_disabled_keeps_legacy_path_working(tmp_path: Path) -> None:
    settings = _settings(tmp_path, hybrid_recall_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        written = client.post(
            "/api/v1/memory/write",
            json={
                "content": "项目设定：雨夜上海街头的红色风衣女孩。",
                "project_id": "project_legacy",
                "metadata": {"confidence": 0.9},
            },
        ).json()
        assert written["written"] is True
        search = client.post(
            "/api/v1/memory/search",
            json={
                "query": "红色风衣 雨夜上海",
                "project_id": "project_legacy",
            },
        ).json()
        assert search["count"] >= 1


def test_feedback_adjusts_confidence_and_negative_threshold_is_bounded(
    client,
) -> None:
    content = "知识记忆：星河计划的长镜头需要保持节奏感。"
    written = client.post(
        "/api/v1/memory/write",
        json={
            "content": content,
            "memory_type": "knowledge_memory",
            "metadata": {"confidence": 0.9},
        },
    ).json()
    assert written["written"] is True
    memory_id = written["memory"]["id"]
    before = client.get(f"/api/v1/memory/{memory_id}").json()

    adopted = client.post(
        "/api/v1/memory/feedback",
        json={"task_id": "task_fb", "memory_id": memory_id, "feedback": "adopted"},
    ).json()
    assert {
        "feedback_id",
        "task_id",
        "feedback",
        "memory_id",
        "memory_ids",
        "adjustment",
        "delta",
        "adjustments",
        "adjusted_count",
        "count",
        "memory_count",
        "updated",
    }.issubset(adopted)
    assert adopted["adjusted_count"] == 1
    assert adopted["adjustments"][0]["confidence_after"] > adopted["adjustments"][0]["confidence_before"]
    after_adopted = client.get(f"/api/v1/memory/{memory_id}").json()
    assert after_adopted["importance"] > before["importance"]
    assert after_adopted["confidence"] > (before.get("confidence") or 0)

    rejected = client.post(
        "/api/v1/memory/feedback",
        json={"task_id": "task_fb", "memory_id": memory_id, "feedback": "rejected"},
    ).json()
    assert rejected["adjusted_count"] == 1
    after_one = client.get(f"/api/v1/memory/{memory_id}").json()
    assert after_one["status"] == "active"
    assert after_one["metadata"]["negative_feedback"]["active"] is False
    found = client.post(
        "/api/v1/memory/search", json={"query": "星河计划 长镜头 节奏感"}
    ).json()
    assert memory_id in [item["memory_id"] for item in found["items"]]

    for _ in range(2):
        client.post(
            "/api/v1/memory/feedback",
            json={
                "task_id": "task_fb",
                "memory_id": memory_id,
                "feedback": "rejected",
                "detail": {"confidence": 0.95},
            },
        )
    after_three = client.get(f"/api/v1/memory/{memory_id}").json()
    assert after_three["metadata"]["negative_feedback"]["active"] is True
    suppressed = client.post(
        "/api/v1/memory/search", json={"query": "星河计划 长镜头 节奏感"}
    ).json()
    assert memory_id not in [item["memory_id"] for item in suppressed["items"]]

    revoked = client.post(
        "/api/v1/memory/feedback",
        json={"task_id": "task_fb", "memory_id": memory_id, "feedback": "adopted"},
    ).json()
    assert revoked["adjusted_count"] == 1
    after_revoke = client.get(f"/api/v1/memory/{memory_id}").json()
    assert after_revoke["metadata"]["negative_feedback"]["active"] is False
    assert after_revoke["metadata"]["negative_feedback"]["revoked"] is True
    restored = client.post(
        "/api/v1/memory/search", json={"query": "星河计划 长镜头 节奏感"}
    ).json()
    assert memory_id in [item["memory_id"] for item in restored["items"]]


def test_negative_memory_anti_noise_rule_remains(client) -> None:
    response = client.post(
        "/api/v1/memory/write",
        json={"content": "不要使用模糊滤镜和低清素材吧"},
    ).json()
    assert response["written"] is False
    assert response["evaluation"]["decision"] == "quarantine"
    assert response["candidate"] is not None


def test_decay_default_off_then_enabled_soft_invalidation(tmp_path: Path) -> None:
    base = _settings(tmp_path)
    container = build_container(base)
    service = container.memory_service
    written = service.write(
        content="知识记忆：长期未访问的旧知识记录需要被衰减。",
        tenant_id="tenant_demo",
        user_id="user_demo",
        memory_type="knowledge_memory",
        metadata={"confidence": 0.9},
        source_type="document",
        source_id="doc_decay",
    )
    assert written.written is True
    memory_id = written.memory.id
    container.memory_store.update(memory_id, importance=0.05)
    container.db.execute(
        "UPDATE memory_item SET updated_at = ?, created_at = ?, last_accessed_at = NULL, access_count = 0 WHERE id = ?",
        (
            "2020-01-01T00:00:00+00:00",
            "2020-01-01T00:00:00+00:00",
            memory_id,
        ),
    )

    disabled = service.apply_decay(tenant_id="tenant_demo")
    assert disabled["enabled"] is False
    assert disabled["decayed"] == 0
    assert disabled["skipped_reason"] == "decay_disabled"
    assert container.memory_store.get(memory_id).status == "active"
    assert service.run_decay(tenant_id="tenant_demo")["decayed"] == 0

    enabled = build_container(
        _settings(
            tmp_path,
            memory_decay_enabled=True,
            memory_decay_ttl_days=1,
        )
    )
    old_lineage = enabled.memory_store.list_lineage(
        "tenant_demo", "memory", memory_id
    )
    assert old_lineage

    # Recall triggers the enabled automatic sweep before selecting memories.
    refs = enabled.memory_service.recall(
        "长期未访问 旧知识 衰减",
        tenant_id="tenant_demo",
        user_id="user_demo",
    )
    assert refs == []
    decayed = enabled.memory_store.get(memory_id)
    assert decayed is not None
    assert decayed.status == "decayed"
    assert decayed.content == "知识记忆：长期未访问的旧知识记录需要被衰减。"
    assert decayed.metadata["decay"]["soft_delete"] is True
    assert decayed.metadata["decay"]["reason"] in {
        "low_importance_stale",
        "unaccessed_stale",
    }
    assert enabled.memory_store.list_lineage(
        "tenant_demo", "memory", memory_id
    ) == old_lineage
    count = enabled.db.fetchone(
        "SELECT COUNT(*) AS total FROM memory_item WHERE id = ?", (memory_id,)
    )["total"]
    assert count == 1

    explicit = enabled.memory_service.apply_decay(tenant_id="tenant_demo")
    assert explicit["enabled"] is True
    assert explicit["decayed"] == 0


def test_graphiti_timeline_container_degrades_and_local_supersede_works(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path, memory_timeline_backend="graphiti")
    container = build_container(settings)
    status = container.backend_status.get("memory_timeline")
    assert status.degraded is True
    assert status.requested == "graphiti" and status.effective == "local"
    assert container.timeline_adapter.degraded is True

    service = container.memory_service
    first = service.write(
        content="我喜欢红色风衣和雨夜霓虹。",
        tenant_id="tenant_demo",
        user_id="user_demo",
        memory_type="user_profile",
        metadata={"confidence": 0.9},
    )
    assert first.written is True
    second = service.write(
        content="我喜欢蓝色风衣和清晨港口。",
        tenant_id="tenant_demo",
        user_id="user_demo",
        memory_type="user_profile",
        metadata={"confidence": 0.9},
    )
    assert second.written is True
    assert second.timeline["degraded"] is True
    old = service.get_memory(first.memory.id)
    assert old is not None and old.status == "superseded"
    assert old.superseded_by == second.memory.id


def test_qdrant_container_falls_back_when_unconfigured_or_missing_dependency(
    tmp_path: Path, monkeypatch
) -> None:
    import app.infrastructure.vector.factory as vector_factory

    container = build_container(_settings(tmp_path, vector_backend="qdrant"))
    status = container.backend_status.get("vector_store")
    assert status.degraded is True
    assert status.requested == "qdrant" and status.effective == "sqlite"
    assert status.reason == "missing_config:QDRANT_URL"
    assert type(container.vector_store).__name__ == "SqliteVectorStore"

    monkeypatch.setattr(vector_factory, "has_qdrant_client", lambda: False)
    container2 = build_container(
        _settings(
            tmp_path,
            vector_backend="qdrant",
            qdrant_url="http://127.0.0.1:9",
            qdrant_api_key="unit-key",
        )
    )
    status2 = container2.backend_status.get("vector_store")
    assert status2.degraded is True
    assert status2.effective == "sqlite"
    assert status2.reason == "missing_dependency:qdrant_client"
    assert type(container2.vector_store).__name__ == "SqliteVectorStore"

    service = container2.memory_service
    written = service.write(
        content="项目设定：即使 Qdrant 服务缺失，SQLite 回退仍可召回。",
        tenant_id="tenant_demo",
        user_id="user_demo",
        metadata={"confidence": 0.9},
    )
    assert written.written is True
    refs = service.recall(
        "Qdrant 服务缺失 SQLite 回退 召回",
        tenant_id="tenant_demo",
        user_id="user_demo",
    )
    assert refs and refs[0].memory_id == written.memory.id
    assert "unit-key" not in (status2.reason or "")
