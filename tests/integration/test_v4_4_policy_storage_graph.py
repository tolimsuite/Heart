from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]
PROMPT = "雨夜上海街头，红色风衣女孩，5秒，16:9"
RICH_MEMORY = (
    "项目设定：麒麟计划的主角是穿红色风衣的女孩，"
    "故事发生在雨夜上海街头，视觉风格是电影感霓虹，这是策略与存储分层测试条目。"
)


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


def test_policy_api_validate_dry_run_activate_tenant_override_rollback(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        policies = client.get("/api/v1/policies").json()
        assert policies["enabled"] is True
        assert policies["degraded"] is False
        assert policies["count"] == 5
        names = {item["name"] for item in policies["items"]}
        assert {"quality", "dedup", "memory", "safety", "quota"} <= names
        dedup = client.get("/api/v1/policies/dedup").json()
        assert dedup["version"] == "1.0.0"
        assert dedup["config"]["semantic_duplicate_threshold"] == 0.92
        assert client.get("/api/v1/policies/unknown").status_code == 404

        validation = client.post(
            "/api/v1/policies/dedup/validate",
            json={
                "version": "2.0.0",
                "config": {
                    "semantic_duplicate_threshold": 0.95,
                    "semantic_suspect_threshold": 0.8,
                },
            },
        ).json()
        assert validation["valid"] is True
        assert validation["dry_run"]["would_change"] is True
        assert "semantic_duplicate_threshold" in validation["dry_run"]["changed_fields"]
        invalid = client.post(
            "/api/v1/policies/dedup/validate",
            json={"config": {"semantic_duplicate_threshold": 1.5}},
        ).json()
        assert invalid["valid"] is False
        assert invalid["errors"]

        dry = client.post(
            "/api/v1/policies/dedup/activate",
            json={
                "version": "2.0.0",
                "config": {
                    "semantic_duplicate_threshold": 0.95,
                    "semantic_suspect_threshold": 0.8,
                },
                "dry_run": True,
                "reason": "dry run check",
            },
        ).json()
        assert dry["dry_run"] is True
        assert dry["applied"] is False
        assert dry["would_change"] is True
        assert client.get("/api/v1/policies/dedup").json()["version"] == "1.0.0"

        activated = client.post(
            "/api/v1/policies/dedup/activate",
            json={
                "version": "2.0.0",
                "config": {
                    "semantic_duplicate_threshold": 0.95,
                    "semantic_suspect_threshold": 0.8,
                },
                "reason": "unit activation",
            },
        )
        assert activated.status_code == 200, activated.text
        activated_body = activated.json()
        assert activated_body["activated"] is True
        assert activated_body["version"] == "2.0.0"
        assert activated_body["config"]["semantic_duplicate_threshold"] == 0.95
        assert client.get("/api/v1/policies/dedup").json()["version"] == "2.0.0"

        # tenant override does not leak to other tenants
        other = client.get(
            "/api/v1/policies/dedup", headers={"X-Tenant-Id": "tenant_b"}
        ).json()
        assert other["version"] == "1.0.0"
        assert other["config"]["semantic_duplicate_threshold"] == 0.92

        rollback = client.post(
            "/api/v1/policies/dedup/rollback",
            json={"version": "1.0.0", "reason": "restore default"},
        )
        assert rollback.status_code == 200, rollback.text
        rolled = rollback.json()
        assert rolled["action"] == "rollback"
        assert rolled["version"] == "1.0.0"
        assert rolled["config"]["semantic_duplicate_threshold"] == 0.92
        db = client.app.state.container.db
        actions = {row["action"] for row in db.fetchall("SELECT action FROM audit_log")}
        assert "policy.activated" in actions
        assert "policy.rolled_back" in actions


def test_storage_tiering_dry_run_execute_and_queryable(tmp_path: Path) -> None:
    with TestClient(
        create_app(
            _settings(
                tmp_path,
                storage_tiering_enabled=True,
                storage_cold_after_days=1,
                storage_archive_prefix="s3://unit-archive",
            )
        )
    ) as client:
        generated = client.post(
            "/api/v1/generation/tasks", json={"raw_prompt": PROMPT}
        ).json()
        assert generated["status"] == "succeeded"
        db = client.app.state.container.db
        db.execute(
            "UPDATE task_run SET created_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
            (generated["task_id"],),
        )
        db.execute(
            "UPDATE audit_log SET created_at = '2000-01-01T00:00:00+00:00' "
            "WHERE tenant_id = 'tenant_demo'"
        )
        db.execute(
            "UPDATE event_store SET created_at = '2000-01-01T00:00:00+00:00' "
            "WHERE tenant_id = 'tenant_demo'"
        )
        dry = client.post(
            "/api/v1/storage/tiering/run", json={"dry_run": True}
        ).json()
        assert dry["enabled"] is True
        assert dry["dry_run"] is True
        assert dry["executed"] is False
        assert dry["counts"]["task_run"] >= 1
        assert dry["counts"]["audit_log"] >= 1
        assert dry["counts"]["event_store"] >= 1
        assert db.fetchone(
            "SELECT storage_tier FROM task_run WHERE id = ?", (generated["task_id"],)
        )["storage_tier"] == "hot"
        assert client.get(f"/api/v1/tasks/{generated['task_id']}").status_code == 200

        executed = client.post(
            "/api/v1/storage/tiering/run", json={"dry_run": False}
        ).json()
        assert executed["enabled"] is True
        assert executed["executed"] is True
        assert executed["degraded"] is False
        assert executed["counts"]["task_run"] >= 1
        assert db.fetchone(
            "SELECT storage_tier FROM task_run WHERE id = ?", (generated["task_id"],)
        )["storage_tier"] == "cold"
        archive = db.fetchone(
            "SELECT * FROM storage_archive WHERE tenant_id = 'tenant_demo' "
            "AND source_table = 'task_run' AND source_id = ?",
            (generated["task_id"],),
        )
        assert archive and archive["status"] == "cold"
        assert archive["archive_uri"].startswith("s3://unit-archive/")
        # metadata remains queryable after cold transition
        task = client.get(f"/api/v1/tasks/{generated['task_id']}")
        assert task.status_code == 200
        assert task.json()["task_id"] == generated["task_id"]
        assert client.get("/api/v1/events").json()["count"] >= 1
        status = client.get("/api/v1/storage/tiering/status").json()
        assert status["enabled"] is True
        assert status["cold_counts"]["task_run"] >= 1
        assert status["archive_count"] >= 1
        assert status["last_run"]["counts"]["task_run"] >= 1
        # tenant isolation: another tenant sees no cold data and cannot run cross-tenant
        assert client.get(
            "/api/v1/storage/tiering/status", headers={"X-Tenant-Id": "tenant_b"}
        ).json()["cold_counts"]["task_run"] == 0
        assert client.post(
            "/api/v1/storage/tiering/run",
            headers={"X-Tenant-Id": "tenant_b"},
            json={"tenant_id": "tenant_demo", "dry_run": True},
        ).status_code == 403


def test_knowledge_graph_local_entities_relations_search_and_tenant_isolation(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        disabled = client.post(
            "/api/v1/knowledge-graph/entities", json={"name": "X"}
        ).json()
        assert disabled["enabled"] is False
        assert disabled["created"] is False
        assert client.get("/api/v1/knowledge-graph/search").json()["count"] == 0

    with TestClient(
        create_app(_settings(tmp_path / "kg", knowledge_graph_enabled=True))
    ) as client:
        a = client.post(
            "/api/v1/knowledge-graph/entities",
            json={
                "name": "红色风衣女孩",
                "entity_type": "character",
                "description": "麒麟计划主角",
            },
        ).json()
        assert a["enabled"] is True
        assert a["created"] is True
        entity_a = a["entity"]
        b = client.post(
            "/api/v1/knowledge-graph/entities",
            json={"name": "雨夜上海街头", "entity_type": "location"},
        ).json()
        entity_b = b["entity"]
        relation = client.post(
            "/api/v1/knowledge-graph/relations",
            json={
                "source_entity_id": entity_a["id"],
                "target_entity_id": entity_b["id"],
                "relation_type": "位于",
                "weight": 0.9,
                "properties": {"source": "unit"},
            },
        ).json()
        assert relation["enabled"] is True
        assert relation["relation"]["relation_type"] == "位于"
        assert relation["relation"]["source_entity_id"] == entity_a["id"]
        search = client.get(
            "/api/v1/knowledge-graph/search", params={"query": "红色风衣"}
        ).json()
        assert search["enabled"] is True
        assert any(item["name"] == "红色风衣女孩" for item in search["entities"])
        rel_search = client.get(
            "/api/v1/knowledge-graph/search", params={"relation_type": "位于"}
        ).json()
        assert any(item["relation_type"] == "位于" for item in rel_search["relations"])
        # tenant isolation
        other = client.get(
            "/api/v1/knowledge-graph/search",
            params={"query": "红色风衣"},
            headers={"X-Tenant-Id": "tenant_b"},
        ).json()
        assert other["count"] == 0
        assert client.post(
            "/api/v1/knowledge-graph/entities",
            headers={"X-Tenant-Id": "tenant_b"},
            json={"name": "B私有", "entity_type": "concept"},
        ).status_code == 200
        assert client.get(
            "/api/v1/knowledge-graph/search", params={"query": "B私有"}
        ).json()["count"] == 0

    # graphiti backend missing config falls back local + explicitly degraded
    with TestClient(
        create_app(
            _settings(
                tmp_path / "fallback",
                knowledge_graph_enabled=True,
                knowledge_graph_backend="graphiti",
            )
        )
    ) as client:
        health = client.get("/health").json()
        kg_status = health["backends"]["knowledge_graph"]
        assert kg_status["degraded"] is True
        assert kg_status["reason"] == "missing_config:graphiti"
        assert kg_status["effective"] == "local"
        result = client.post(
            "/api/v1/knowledge-graph/entities", json={"name": "本地回退实体"}
        ).json()
        assert result["enabled"] is True
        assert result["degraded"] is True
        assert result["created"] is True
        assert client.get(
            "/api/v1/knowledge-graph/search", params={"query": "本地回退"}
        ).json()["count"] == 1


def test_multimodal_memory_types_toggle_and_kg_memory_filter(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path / "off"))) as client:
        body = client.post(
            "/api/v1/memory/write",
            json={
                "content": RICH_MEMORY,
                "scope": "project",
                "memory_type": "image_memory",
                "metadata": {"modality": "image", "asset_uri": "local://img/1.png"},
            },
        ).json()
        assert body["written"] is True
        assert body["memory"]["memory_type"] == "project_memory"

    with TestClient(
        create_app(
            _settings(
                tmp_path / "on",
                multimodal_enabled=True,
                knowledge_graph_enabled=True,
            )
        )
    ) as client:
        body = client.post(
            "/api/v1/memory/write",
            json={
                "content": RICH_MEMORY,
                "scope": "project",
                "memory_type": "image_memory",
                "modality": "image",
                "asset_type": "image",
                "asset_uri": "local://img/2.png",
                "entity_names": ["多模态主角"],
                "relations": [
                    {"source": "多模态主角", "target": "雨夜上海街头", "relation_type": "出现在"}
                ],
            },
        ).json()
        assert body["written"] is True
        memory = body["memory"]
        assert memory["memory_type"] == "image_memory"
        assert memory["metadata"]["modality"] == "image"
        assert memory["metadata"]["asset_uri"] == "local://img/2.png"
        memory_id = memory["id"]
        kg_entities = client.get(
            "/api/v1/knowledge-graph/search", params={"entity_name": "多模态主角"}
        ).json()
        assert kg_entities["entity_count"] >= 1
        assert kg_entities["entities"][0]["memory_id"] == memory_id
        rels = client.get(
            "/api/v1/knowledge-graph/search", params={"relation_type": "出现在"}
        ).json()
        assert rels["relation_count"] >= 1
        assert rels["relations"][0]["memory_id"] == memory_id
        filtered = client.post(
            "/api/v1/memory/search",
            json={"query": "麒麟计划 红色风衣", "entity_name": "多模态主角"},
        ).json()
        assert any(item["memory_id"] == memory_id for item in filtered["items"])
        none = client.post(
            "/api/v1/memory/search",
            json={"query": "麒麟计划 红色风衣", "entity_name": "不存在实体"},
        ).json()
        assert none["count"] == 0
