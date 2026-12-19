from __future__ import annotations


def test_memory_recall_injection_and_lineage(client):
    content = (
        "项目设定：麒麟计划的主角是穿红色风衣的女孩，"
        "故事发生在雨夜上海街头，视觉风格是电影感霓虹。"
    )
    write_response = client.post(
        "/api/v1/memory/write",
        json={
            "content": content,
            "project_id": "project_demo",
            "canvas_id": "canvas_demo",
            "source_type": "document",
            "source_id": "doc_kylin",
        },
    )
    assert write_response.status_code == 200, write_response.text
    written = write_response.json()
    assert written["written"] is True
    memory_id = written["memory"]["id"]

    generation = client.post(
        "/api/v1/generation/tasks",
        json={
            "raw_prompt": "麒麟计划的雨夜上海街头，红色风衣女孩撑伞走过霓虹灯，电影感，5秒",
            "project_id": "project_demo",
            "canvas_id": "canvas_demo",
        },
    )
    assert generation.status_code == 200, generation.text
    body = generation.json()
    recalled_ids = [item["memory_id"] for item in body["memory_refs"]]
    assert memory_id in recalled_ids
    assert any(
        ref.get("memory_id") == memory_id
        for ref in body["enhanced_prompt"]["references"]
        if isinstance(ref, dict)
    )

    search = client.post(
        "/api/v1/memory/search",
        json={
            "query": "麒麟计划 红色风衣",
            "project_id": "project_demo",
            "canvas_id": "canvas_demo",
            "top_k": 5,
        },
    )
    assert search.status_code == 200
    results = search.json()["items"]
    assert results
    assert any(item["memory_id"] == memory_id for item in results)
    assert isinstance(results[0]["lineage"], list)

    lineage = client.get(f"/api/v1/memory/{memory_id}/lineage")
    assert lineage.status_code == 200
    assert lineage.json()["lineage"]


def test_memory_write_dedup_and_review(client):
    payload = {
        "content": "知识记忆：分镜连续性需要保持角色服装、道具状态和空间轴线一致。",
        "project_id": "project_demo",
        "memory_type": "knowledge_memory",
    }
    first = client.post("/api/v1/memory/write", json=payload).json()
    assert first["written"] is True
    first_id = first["memory"]["id"]

    second = client.post("/api/v1/memory/write", json=payload).json()
    assert second["dedup"]["decision"] == "duplicate"
    assert second["dedup"]["relation_id"]
    assert second["memory"]["duplicate_of_memory_id"] == first_id
    assert second["memory"]["similarity"] == 1.0

    review = client.post(
        "/api/v1/dedup/review",
        json={
            "relation_id": second["dedup"]["relation_id"],
            "decision": "keep",
            "note": "人工确认保留重复记录用于审计",
        },
    )
    assert review.status_code == 200, review.text
    assert review.json()["reviewed_decision"] == "keep"


def test_memory_admission_rejects_chitchat_and_system_prompt(client):
    chitchat = client.post(
        "/api/v1/memory/write", json={"content": "你好"}
    ).json()
    system_prompt = client.post(
        "/api/v1/memory/write",
        json={
            "content": "enhanced_prompt: Subject: test; Scene: test",
            "source_type": "enhanced_prompt",
        },
    ).json()

    assert chitchat["written"] is False
    assert chitchat["evaluation"]["decision"] == "reject"
    assert system_prompt["written"] is False
    assert system_prompt["evaluation"]["decision"] == "reject"
    assert system_prompt["evaluation"]["pollution_risk"] >= 0.9


def test_low_confidence_memory_is_quarantined_then_promoted(client):
    response = client.post(
        "/api/v1/memory/write",
        json={
            "content": "项目设定：主角穿红色风衣，故事发生在雨夜上海。",
            "metadata": {"confidence": 0.2},
        },
    ).json()
    assert response["written"] is False
    assert response["evaluation"]["decision"] == "quarantine"
    candidate_id = response["candidate"]["id"]
    assert candidate_id

    candidates = client.get("/api/v1/memory/candidates").json()["items"]
    assert any(item["id"] == candidate_id for item in candidates)

    promoted = client.post(f"/api/v1/memory/candidates/{candidate_id}/promote")
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["status"] == "active"
    assert client.get("/api/v1/memory/candidates").json()["items"] == []

    metrics = client.get("/api/v1/memory/metrics/summary").json()
    assert metrics["quarantine_promotion_rate"] > 0


def test_revoke_memory_writes_by_task_id(client):
    written = client.post(
        "/api/v1/memory/write",
        json={
            "content": "任务产物：麒麟计划雨夜街头的分镜摘要。",
            "source_type": "generation_task",
            "source_id": "task_to_revoke",
            "metadata": {"task_id": "task_to_revoke", "confidence": 0.9},
        },
    ).json()
    assert written["written"] is True
    memory_id = written["memory"]["id"]

    revoked = client.post(
        "/api/v1/memory/revoke",
        json={"tenant_id": "tenant_demo", "task_id": "task_to_revoke"},
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked_memory_count"] >= 1
    assert client.get(f"/api/v1/memory/{memory_id}").json()["status"] == "forgotten"
