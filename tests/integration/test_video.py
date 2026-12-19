from __future__ import annotations


def _create_video(client) -> str:
    response = client.post(
        "/api/v1/videos",
        json={
            "uri": "mock://videos/demo-rain.mp4",
            "filename": "demo-rain.mp4",
            "metadata": {"duration_ms": 12000, "width": 1280, "height": 720},
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["video_id"]


def test_video_fingerprint_placeholder_dedup(client):
    first = client.post(
        "/api/v1/videos",
        json={"uri": "mock://videos/same-source.mp4", "filename": "same-source.mp4"},
    ).json()
    second = client.post(
        "/api/v1/videos",
        json={"uri": "mock://videos/same-source.mp4", "filename": "same-source.mp4"},
    ).json()
    assert first["video_fingerprint"]["placeholder"] is True
    assert second["duplicate_of_video_id"] == first["video_id"]


def test_video_decompose_rerun_lineage_and_duplicate_detection(client):
    video_id = _create_video(client)
    initial_payload = {
        "video_id": video_id,
        "pipeline_version": "video-pipeline-v1",
        "idempotency_key": "demo-initial-1",
        "trigger_type": "initial",
    }
    initial = client.post("/api/v1/decompose-tasks", json=initial_payload)
    assert initial.status_code == 200, initial.text
    initial_body = initial.json()
    assert initial_body["status"] == "succeeded"
    assert initial_body["result"]["counts"]["segments"] >= 4
    assert initial_body["result"]["counts"]["artifacts"] >= 2
    assert initial_body["result"]["counts"]["memory_written"] >= 2

    replay = client.post("/api/v1/decompose-tasks", json=initial_payload).json()
    assert replay["idempotent_replay"] is True
    assert replay["task_id"] == initial_body["task_id"]

    segments = client.get(f"/api/v1/videos/{video_id}/segments")
    assert segments.status_code == 200
    payload = segments.json()
    assert payload["count"] >= 4
    scene_segment = next(item for item in payload["segments"] if item["segment_type"] == "scene")
    shot_segment = next(item for item in payload["segments"] if item["segment_type"] == "shot")
    assert shot_segment["parent_segment_id"] == scene_segment["id"]
    assert shot_segment["artifacts"]
    assert shot_segment["memory_items"]

    rerun = client.post(
        "/api/v1/decompose-tasks",
        json={
            "video_id": video_id,
            "parent_task_id": initial_body["task_id"],
            "depth": 1,
            "pipeline_version": "video-pipeline-v1.1",
            "trigger_type": "rerun",
            "rerun": True,
            "idempotency_key": "demo-rerun-1",
        },
    )
    assert rerun.status_code == 200, rerun.text
    rerun_body = rerun.json()
    assert rerun_body["status"] == "succeeded"
    assert rerun_body["parent_task_id"] == initial_body["task_id"]
    assert rerun_body["depth"] == 1
    assert rerun_body["pipeline_version"] == "video-pipeline-v1.1"
    assert rerun_body["result"]["counts"]["memory_duplicates"] >= 1
    quality_rows = client.app.state.container.db.fetchall(
        "SELECT target_type, decision FROM quality_evaluation WHERE target_type = 'decomposition'"
    )
    assert quality_rows
    assert all(row["target_type"] == "decomposition" for row in quality_rows)

    task = client.get(f"/api/v1/tasks/{rerun_body['task_id']}").json()
    assert task["parent_task_id"] == initial_body["task_id"]
    assert task["depth"] == 1
    assert task["pipeline_version"] == "video-pipeline-v1.1"
    assert any(
        row["relation"] == "rerun_of" and row["parent_id"] == initial_body["task_id"]
        for row in task["lineage"]
    )


def test_video_recursive_task_creates_child_scope_tasks(client):
    video_id = _create_video(client)
    parent = client.post(
        "/api/v1/decompose-tasks",
        json={
            "video_id": video_id,
            "pipeline_version": "video-pipeline-v1",
            "idempotency_key": "demo-recursive-parent",
            "options": {"recursive": True, "max_depth": 2},
        },
    )
    assert parent.status_code == 200, parent.text
    parent_body = parent.json()
    assert parent_body["result"]["recursive_plan"]["should_recurse"] is True
    child_ids = parent_body["result"]["child_task_ids"]
    assert child_ids

    child_task = client.get(f"/api/v1/tasks/{child_ids[0]}").json()
    assert child_task["parent_task_id"] == parent_body["task_id"]
    assert child_task["depth"] == 1
    assert child_task["trigger_type"] == "recursive"
    assert child_task["pipeline_version"] == "video-pipeline-v1"
