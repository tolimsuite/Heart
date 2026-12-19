from __future__ import annotations

from app.domain.ids import sha256_text


def _generation_payload() -> dict:
    return {
        "raw_prompt": "契约回归：雨夜上海街头，红色风衣女孩撑伞，电影感，5秒，16:9",
        "project_id": "project_contract",
        "canvas_id": "canvas_contract",
    }


def test_api_paths_are_frozen(client):
    schema = client.get("/openapi.json").json()
    expected = {
        "/api/v1/generation/tasks",
        "/api/v1/videos",
        "/api/v1/decompose-tasks",
        "/api/v1/tasks/{task_id}",
        "/api/v1/tasks/{task_id}/audit",
        "/api/v1/videos/{video_id}/segments",
        "/api/v1/memory/search",
        "/api/v1/memory/write",
        "/api/v1/memory/{memory_id}",
        "/api/v1/memory/{memory_id}/lineage",
        "/api/v1/memory/metrics/summary",
        "/api/v1/memory/candidates",
        "/api/v1/memory/candidates/{candidate_id}/promote",
        "/api/v1/memory/revoke",
        "/api/v1/dedup/review",
        "/api/v1/memory/feedback",
    }
    assert expected.issubset(set(schema["paths"]))

    generation = schema["components"]["schemas"]["GenerationTaskRequest"]["properties"]
    assert {"raw_prompt", "tenant_id", "user_id", "project_id", "canvas_id"}.issubset(
        generation
    )


def test_generation_response_contract(client):
    response = client.post("/api/v1/generation/tasks", json=_generation_payload())
    assert response.status_code == 200, response.text
    body = response.json()
    required = {
        "task_id",
        "trace_id",
        "status",
        "enhanced_prompt",
        "memory_refs",
        "quality_result",
        "result",
        "harness",
        "provider_input",
        "precheck",
        "memory_write",
    }
    assert required.issubset(body)
    assert body["provider_input"]["raw_prompt_passthrough"] is False
    assert body["provider_input"]["prompt_sha256"] != sha256_text(
        _generation_payload()["raw_prompt"]
    )
    assert {"modality_scores", "cross_modal_scores", "failure_modes", "decision"}.issubset(
        body["quality_result"]
    )

    audit = client.get(f"/api/v1/tasks/{body['task_id']}/audit").json()
    assert {"task_id", "trace_id", "events"}.issubset(audit)


def test_memory_write_search_and_dedup_relation_contract(client):
    payload = {
        "content": "契约记忆：项目主线保持红色风衣与雨夜霓虹的视觉一致性。",
        "project_id": "project_contract",
        "source_type": "manual_note",
        "metadata": {"confidence": 0.9},
    }
    first = client.post("/api/v1/memory/write", json=payload)
    assert first.status_code == 200, first.text
    body = first.json()
    assert {"written", "memory", "evaluation", "filter", "clean", "dedup", "candidate"}.issubset(
        body
    )
    assert {"worth_remembering", "memory_type", "scope", "importance", "confidence", "ttl_at", "source_type", "pollution_risk", "decision"}.issubset(
        body["evaluation"]
    )
    assert body["evaluation"]["decision"] in {"accept", "quarantine", "reject"}
    assert {"id", "tenant_id", "memory_type", "scope", "content", "status"}.issubset(
        body["memory"]
    )

    second = client.post("/api/v1/memory/write", json=payload).json()
    relation_id = second["dedup"].get("relation_id")
    assert connection_relation_id(relation_id)

    relation = client.post(
        "/api/v1/dedup/review",
        json={"relation_id": relation_id, "decision": "keep", "note": "契约冻结复核"},
    )
    assert relation.status_code == 200, relation.text
    relation_body = relation.json()
    assert {
        "level",
        "dedup_level",
        "similarity",
        "time_offset_ms",
        "source_segment_range",
        "target_segment_range",
        "decision",
        "reviewed_decision",
    }.issubset(relation_body)

    search = client.post(
        "/api/v1/memory/search",
        json={"query": "红色风衣 雨夜霓虹", "project_id": "project_contract"},
    )
    assert search.status_code == 200, search.text
    assert {"query", "count", "memory_refs", "items"}.issubset(search.json())


def connection_relation_id(relation_id: str | None) -> bool:
    return isinstance(relation_id, str) and relation_id.startswith("dedup_")


def test_video_task_and_segments_contract(client):
    video = client.post(
        "/api/v1/videos",
        json={"uri": "mock://contract/video.mp4", "filename": "contract.mp4"},
    )
    assert video.status_code == 200, video.text
    video_body = video.json()
    assert {"video_id", "uri", "sha256", "video_fingerprint", "duplicate_of_video_id", "status"}.issubset(
        video_body
    )
    video_id = video_body["video_id"]

    task = client.post(
        "/api/v1/decompose-tasks",
        json={
            "video_id": video_id,
            "idempotency_key": "contract-video-1",
            "pipeline_version": "video-pipeline-v1",
        },
    )
    assert task.status_code == 200, task.text
    task_body = task.json()
    assert {"task_id", "status", "result", "idempotent_replay"}.issubset(task_body)
    assert {"counts", "segments_preview", "recursive_plan", "quality_summary"}.issubset(
        task_body["result"]
    )

    task_detail = client.get(f"/api/v1/tasks/{task_body['task_id']}")
    assert task_detail.status_code == 200
    detail = task_detail.json()
    assert {"task_id", "status", "output", "children", "lineage", "segment_count"}.issubset(
        detail
    )

    segments = client.get(f"/api/v1/videos/{video_id}/segments")
    assert segments.status_code == 200
    segments_body = segments.json()
    assert {"video_id", "video", "count", "segments"}.issubset(segments_body)
    if segments_body["segments"]:
        assert {"id", "segment_type", "artifacts", "memory_items"}.issubset(
            segments_body["segments"][0]
        )


def test_memory_metrics_and_candidate_contract(client):
    metrics = client.get(
        "/api/v1/memory/metrics/summary", params={"tenant_id": "tenant_demo"}
    )
    assert metrics.status_code == 200
    assert {
        "tenant_id",
        "write_attempts",
        "write_rejection_rate",
        "quarantine_promotion_rate",
        "conflict_rate",
        "user_deletion_rate",
        "counts",
    }.issubset(metrics.json())

    candidates = client.get(
        "/api/v1/memory/candidates", params={"tenant_id": "tenant_demo"}
    )
    assert candidates.status_code == 200
    assert {"items"}.issubset(candidates.json())
