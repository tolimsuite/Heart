from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.core.contracts import GenerationTaskRequest
from app.core.config.settings import Settings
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


def _create_video(client, name: str, **metadata) -> str:
    payload = {
        "uri": f"mock://videos/{name}.mp4",
        "filename": f"{name}.mp4",
        "metadata": {
            "duration_ms": 12000,
            "width": 1280,
            "height": 720,
            "project_id": "project_v33",
            "canvas_id": "canvas_v33",
            **metadata,
        },
    }
    response = client.post("/api/v1/videos", json=payload)
    assert response.status_code == 200, response.text
    return response.json()["video_id"]


def test_manual_scoped_rerun_reuse_and_version_tree_diff(client) -> None:
    video_id = _create_video(client, "v33-scope")
    initial = client.post(
        "/api/v1/decompose-tasks",
        json={
            "video_id": video_id,
            "idempotency_key": "v33-initial",
            "trigger_type": "initial",
        },
    )
    assert initial.status_code == 200, initial.text
    initial_body = initial.json()
    assert initial_body["status"] == "succeeded"
    assert initial_body["result"]["reused_segment_count"] == 0
    assert initial_body["result"]["recomputed_segment_count"] == 6

    segments = client.get(f"/api/v1/videos/{video_id}/segments").json()["segments"]
    target_shot = next(
        item
        for item in segments
        if item["segment_type"] == "shot"
        and item["metadata"].get("scene_index") == 1
        and item["metadata"].get("shot_index") == 1
    )

    manual = client.post(
        "/api/v1/decompose-tasks",
        json={
            "video_id": video_id,
            "parent_task_id": initial_body["task_id"],
            "trigger_type": "manual",
            "scope_json": {"segment_ids": [target_shot["id"]]},
            "idempotency_key": "v33-manual-scope",
        },
    )
    assert manual.status_code == 200, manual.text
    body = manual.json()
    assert body["status"] == "succeeded"
    result = body["result"]
    assert result["counts"]["segments"] == 2
    assert result["reused_segment_count"] == 4
    assert result["recomputed_segment_count"] == 2
    assert result["reused_segment_ids"]
    assert result["scope"]["resolved_segment_ids"] == [target_shot["id"]]
    assert result["scope"]["shot_pairs"] == [[1, 1]]
    assert "diff_summary" in result

    task = client.get(f"/api/v1/tasks/{body['task_id']}").json()
    assert task["parent_task_id"] == initial_body["task_id"]
    assert task["trigger_type"] == "manual"
    assert task["depth"] == 1
    assert task["segment_count"] == 2
    assert any(
        edge["relation"] == "derived_from"
        and edge["parent_id"] == initial_body["task_id"]
        for edge in task["lineage"]
    )

    tree = client.get(f"/api/v1/videos/{video_id}/version-tree").json()
    assert tree["count"] == 2
    nodes = {node["task_id"]: node for node in tree["nodes"]}
    assert nodes[initial_body["task_id"]]["depth"] == 0
    assert nodes[body["task_id"]]["parent_task_id"] == initial_body["task_id"]
    assert tree["root_task_ids"] == [initial_body["task_id"]]
    assert any(edge["relation"] == "derived_from" for edge in tree["edges"])

    task_tree = client.get(
        f"/api/v1/tasks/{body['task_id']}/version-tree"
    ).json()
    assert task_tree["focused_task_id"] == body["task_id"]
    assert task_tree["count"] == 2

    diff = client.get(
        f"/api/v1/tasks/{initial_body['task_id']}/diff",
        params={"against_task_id": body["task_id"]},
    )
    assert diff.status_code == 200, diff.text
    diff_body = diff.json()
    assert diff_body["segments"]["base_count"] == 6
    assert diff_body["segments"]["target_count"] == 2
    assert diff_body["segments"]["removed"]
    assert "segments" in diff_body["changed_fields"]
    assert diff_body["diff_summary"]["removed_segment_count"] >= 1

    # Incremental decomposition uses the same scope-filtered path.
    incremental = client.post(
        "/api/v1/decompose-tasks",
        json={
            "video_id": video_id,
            "parent_task_id": initial_body["task_id"],
            "trigger_type": "incremental",
            "scope_json": {"scene_index": 2},
            "idempotency_key": "v33-incremental-scene2",
        },
    ).json()
    assert incremental["status"] == "succeeded"
    assert incremental["result"]["counts"]["segments"] == 3
    assert incremental["result"]["reused_segment_count"] == 3
    assert incremental["result"]["recomputed_segment_count"] == 3


def test_recursive_shot_granularity_creates_child_tasks(client) -> None:
    video_id = _create_video(client, "v33-recursive-shot")
    response = client.post(
        "/api/v1/decompose-tasks",
        json={
            "video_id": video_id,
            "idempotency_key": "v33-recursive-shot-root",
            "options": {
                "recursive": True,
                "max_depth": 2,
                "recursive_granularity": "shot",
            },
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    plan = body["result"]["recursive_plan"]
    assert plan["should_recurse"] is True
    assert plan["child_scopes"]
    assert all(scope["scope_type"] == "shot" for scope in plan["child_scopes"])
    assert all(scope.get("shot_index") is not None for scope in plan["child_scopes"])
    child_ids = body["result"]["child_task_ids"]
    assert child_ids
    child = client.get(f"/api/v1/tasks/{child_ids[0]}").json()
    assert child["parent_task_id"] == body["task_id"]
    assert child["depth"] == 1
    assert child["trigger_type"] == "recursive"
    assert child["status"] == "succeeded"
    assert any(
        edge["relation"] == "recursive_child" for edge in child["lineage"]
    )
    assert child["output"]["scope"]["scope_type"] == "shot"
    assert child["output"]["scope"]["shot_index"] is not None
    assert child["segment_count"] == 2


def test_cross_video_semantic_segment_dedup_keeps_data(client) -> None:
    first_video = _create_video(client, "v33-semantic-one")
    second_video = _create_video(client, "v33-semantic-two")
    first = client.post(
        "/api/v1/decompose-tasks",
        json={"video_id": first_video, "idempotency_key": "v33-sem-first"},
    ).json()
    assert first["status"] == "succeeded"
    assert first["result"]["counts"]["semantic_duplicates"] == 0

    before_segments = client.get(
        f"/api/v1/videos/{first_video}/segments"
    ).json()["count"]
    second = client.post(
        "/api/v1/decompose-tasks",
        json={"video_id": second_video, "idempotency_key": "v33-sem-second"},
    ).json()
    assert second["status"] == "succeeded"
    assert second["result"]["counts"]["semantic_duplicates"] == 4
    details = second["result"]["semantic_duplicates_detail"]
    assert len(details) == 4
    assert all(item["decision"] in {"duplicate", "suspected_duplicate"} for item in details)
    assert all(item["candidate_segment_id"] for item in details)
    assert all(item["relation_id"] for item in details)
    assert all(item["similarity"] >= 0.9 for item in details)

    container = client.app.state.container
    relations = container.db.fetchall(
        """
        SELECT * FROM dedup_relation
         WHERE tenant_id = ? AND dedup_level = 'semantic_segment'
         ORDER BY created_at
        """,
        ("tenant_demo",),
    )
    assert len(relations) >= 4
    assert all(row["decision"] in {"duplicate", "suspected_duplicate"} for row in relations)
    assert all(row["source_type"] == "segment" for row in relations)
    assert all(row["candidate_type"] == "segment" for row in relations)
    assert all(row["similarity"] >= 0.9 for row in relations)
    assert all(row["time_offset_ms"] is not None for row in relations)
    assert all(row["source_segment_range"] and row["target_segment_range"] for row in relations)
    assert all("tenant_demo" in row["tenant_id"] for row in relations)

    # Original segments are never physically deleted.
    after_segments = client.get(
        f"/api/v1/videos/{first_video}/segments"
    ).json()["count"]
    assert after_segments == before_segments
    segment_count = container.db.fetchone("SELECT COUNT(*) AS total FROM segment")["total"]
    assert segment_count >= 12
    reviews = client.get("/api/v1/quality/reviews", params={"kind": "dedup_relation"}).json()
    assert reviews["items"]


def test_semantic_judge_missing_config_degrades_to_fast_gate(tmp_path: Path) -> None:
    app = create_app(
        _settings(
            tmp_path,
            semantic_judge_backend="api",
            deep_judge_mode="always",
        )
    )
    with TestClient(app) as client:
        health = client.get("/health").json()
        assert health["backends"]["semantic_judge"]["degraded"] is True
        assert health["backends"]["semantic_judge"]["requested"] == "api"
        assert health["backends"]["semantic_judge"]["effective"] == "mock"
        assert (
            health["backends"]["semantic_judge"]["reason"]
            == "missing_credentials:semantic_judge"
        )
        response = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        deep = body["quality_result"]["details"]["deep_judge"]
        assert deep["degraded"] is True
        assert deep["fallback"] == "fast_gate"
        assert body["status"] == "succeeded"


def test_auto_retry_disabled_and_limited_with_full_pipeline(tmp_path: Path) -> None:
    disabled_app = create_app(_settings(tmp_path))
    with TestClient(disabled_app) as client:
        body = client.post(
            "/api/v1/generation/tasks",
            json={
                "raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9",
                "options": {"simulation_mode": "quality_fail"},
            },
        ).json()
        assert body["status"] == "failed_quality_gate"
        assert body["retry_count"] == 0
        assert body["auto_retry"]["enabled"] is False
        rows = client.app.state.container.db.fetchall(
            "SELECT id FROM task_run WHERE task_type = 'generation'"
        )
        assert len(rows) == 1

    retry_root = tmp_path / "retry"
    app = create_app(
        _settings(
            retry_root,
            auto_retry_enabled=True,
            auto_retry_max_attempts=2,
        )
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/generation/tasks",
            json={
                "raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9",
                "options": {"simulation_mode": "quality_fail"},
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "failed_quality_gate"
        assert body["retry_count"] == 2
        assert body["retry_reason"]
        assert body["parent_task_id"]
        assert body["root_task_id"]
        assert body["auto_retry"]["enabled"] is True
        assert body["auto_retry"]["attempt"] == 2
        assert body["auto_retry"]["will_retry"] is False

        container = app.state.container
        rows = container.db.fetchall(
            "SELECT id, parent_task_id, depth, trigger_type, status FROM task_run "
            "WHERE task_type = 'generation' ORDER BY created_at, id"
        )
        assert len(rows) == 3
        assert [row["trigger_type"] for row in rows] == [
            "initial",
            "auto_retry",
            "auto_retry",
        ]
        assert [row["depth"] for row in rows] == [0, 1, 2]
        assert rows[0]["parent_task_id"] is None
        assert rows[1]["parent_task_id"] == rows[0]["id"]
        assert rows[2]["parent_task_id"] == rows[1]["id"]

        scheduled = container.db.fetchall(
            "SELECT action, detail_json FROM audit_log "
            "WHERE action = 'generation.retry.scheduled'"
        )
        assert len(scheduled) == 2
        assert "retry_reason" in scheduled[0]["detail_json"]
        exhausted = container.db.fetchall(
            "SELECT action FROM audit_log WHERE action = 'generation.retry.exhausted'"
        )
        assert exhausted
        # The retry task ran the whole enhanced pipeline (not raw passthrough).
        audit = client.get(f"/api/v1/tasks/{body['task_id']}/audit").json()
        actions = [event["action"] for event in audit["events"]]
        assert "prompt.parsed" in actions
        assert "prompt.enhanced.harnessed.validated" in actions
        assert "provider.call.started" in actions
        started = next(
            event for event in audit["events"] if event["action"] == "provider.call.started"
        )
        assert started["detail"]["raw_prompt_field_present"] is False
        assert body["provider_input"]["raw_prompt_passthrough"] is False
        lineage = client.get(f"/api/v1/tasks/{body['task_id']}").json()["lineage"]
        assert any(edge["relation"] == "auto_retry_of" for edge in lineage)

        # Non-retryable safety failures are not retried.
        quality_stub = SimpleNamespace(
            decision="fail",
            failure_modes=["内容安全风险"],
            details={"safety": {"blocked": True}},
        )
        retry = container.orchestrator._maybe_auto_retry(
            request=GenerationTaskRequest(raw_prompt="safe prompt"),
            context=SimpleNamespace(trace_id="trace_unit"),
            task_id=body["task_id"],
            response={"status": "failed_quality_gate"},
            quality_result=quality_stub,
            retry_count=0,
            retry_root_task_id=None,
        )
        assert retry is None
        declined = container.db.fetchall(
            "SELECT action FROM audit_log WHERE action = 'generation.retry.declined'"
        )
        assert declined
