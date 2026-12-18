from __future__ import annotations

import json
import sys
import tempfile
import warnings
from pathlib import Path

from fastapi.testclient import TestClient
from starlette.exceptions import StarletteDeprecationWarning

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

warnings.filterwarnings(
    "ignore",
    message="Using `httpx` with `starlette.testclient` is deprecated.*",
    category=StarletteDeprecationWarning,
)

from app.config.settings import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


def _print_json(title: str, value) -> None:
    print(f"\n{title}")
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    data_dir = Path(tempfile.mkdtemp(prefix="memory-gateway-demo-"))
    settings = Settings(
        base_dir=PROJECT_ROOT,
        data_dir=data_dir,
        db_path=data_dir / "memory_gateway.db",
        object_dir=data_dir / "objects",
        vector_path=data_dir / "vectors.json",
        harness_dir=PROJECT_ROOT / "configs" / "harness",
    )
    app = create_app(settings)

    print("=" * 78)
    print("Memory-Enhanced AI Orchestration Gateway · V1 Demo")
    print(f"temporary data dir: {data_dir}")
    print("=" * 78)

    with TestClient(app) as client:
        # --------------------------------------------------------------
        # 0. Seed a project memory so generation can recall it.
        # --------------------------------------------------------------
        seed_content = (
            "项目设定：麒麟计划的主角是穿红色风衣的女孩，"
            "故事发生在雨夜上海街头，视觉风格是电影感霓虹。"
        )
        seed = client.post(
            "/api/v1/memory/write",
            json={
                "content": seed_content,
                "project_id": "project_demo",
                "canvas_id": "canvas_demo",
                "source_type": "document",
                "source_id": "doc_kylin",
            },
        )
        assert seed.status_code == 200, seed.text
        seed_body = seed.json()
        seed_memory_id = seed_body["memory"]["id"]
        print("\n[0] seed memory written:", seed_memory_id, seed_body["dedup"]["decision"])

        # --------------------------------------------------------------
        # 1. Generation loop
        # --------------------------------------------------------------
        raw_prompt = (
            "麒麟计划的雨夜上海街头，穿红色风衣的女孩撑伞走过霓虹灯，"
            "电影感，镜头缓慢推进，5秒，16:9"
        )
        gen = client.post(
            "/api/v1/generation/tasks",
            json={
                "raw_prompt": raw_prompt,
                "project_id": "project_demo",
                "canvas_id": "canvas_demo",
            },
        )
        assert gen.status_code == 200, gen.text
        gen_body = gen.json()
        print("\n[1] generation loop")
        print("    task_id:       ", gen_body["task_id"])
        print("    status:        ", gen_body["status"])
        print("    memory_refs:   ", [ref["memory_id"] for ref in gen_body["memory_refs"]])
        print("    enhanced?:     ", gen_body["enhanced_prompt"]["enhanced"])
        print("    quality:       ", gen_body["quality_result"]["decision"],
              gen_body["quality_result"]["quality_score"])
        print("    raw passthrough:", gen_body["provider_input"]["raw_prompt_passthrough"])
        print("    provider hash: ", gen_body["provider_input"]["prompt_sha256"])
        print("    memory write:  ", gen_body["memory_write"])
        assert seed_memory_id in [ref["memory_id"] for ref in gen_body["memory_refs"]]
        assert gen_body["provider_input"]["raw_prompt_passthrough"] is False

        audit = client.get(f"/api/v1/tasks/{gen_body['task_id']}/audit").json()
        print("    audit actions: ", [event["action"] for event in audit["events"]])

        # --------------------------------------------------------------
        # 2. Memory search + lineage
        # --------------------------------------------------------------
        search = client.post(
            "/api/v1/memory/search",
            json={
                "query": "麒麟计划 红色风衣 雨夜上海",
                "project_id": "project_demo",
                "canvas_id": "canvas_demo",
                "top_k": 5,
            },
        ).json()
        print("\n[2] memory search")
        print("    count:         ", search["count"])
        if search["items"]:
            first = search["items"][0]
            print("    first memory:  ", first["memory_id"], first["memory_type"])
            print("    score:         ", first["score"])
            lineage = client.get(f"/api/v1/memory/{first['memory_id']}/lineage").json()
            print("    lineage edges: ", lineage["lineage"])

        # --------------------------------------------------------------
        # 3. Video decomposition loop
        # --------------------------------------------------------------
        video = client.post(
            "/api/v1/videos",
            json={
                "uri": "mock://videos/demo-rain.mp4",
                "filename": "demo-rain.mp4",
                "metadata": {"duration_ms": 12000, "width": 1280, "height": 720},
            },
        ).json()
        video_id = video["video_id"]
        initial = client.post(
            "/api/v1/decompose-tasks",
            json={
                "video_id": video_id,
                "pipeline_version": "video-pipeline-v1",
                "idempotency_key": "demo-video-initial",
                "trigger_type": "initial",
            },
        ).json()
        print("\n[3] video decomposition")
        print("    video_id:      ", video_id)
        print("    task_id:       ", initial["task_id"])
        print("    counts:        ", initial["result"]["counts"])

        segments = client.get(f"/api/v1/videos/{video_id}/segments").json()
        print("    segments:      ", segments["count"])
        first_shot = next(
            item for item in segments["segments"] if item["segment_type"] == "shot"
        )
        print("    first shot:    ", first_shot["id"], first_shot["summary"][:60])
        print("    keyframes:     ", [artifact["uri"] for artifact in first_shot["artifacts"]])
        print("    memory items:  ", [m["id"] for m in first_shot["memory_items"]])

        rerun = client.post(
            "/api/v1/decompose-tasks",
            json={
                "video_id": video_id,
                "parent_task_id": initial["task_id"],
                "depth": 1,
                "pipeline_version": "video-pipeline-v1.1",
                "trigger_type": "rerun",
                "rerun": True,
                "idempotency_key": "demo-video-rerun",
            },
        ).json()
        print("    rerun task:    ", rerun["task_id"],
              "parent=", rerun["parent_task_id"], "depth=", rerun["depth"])
        print("    rerun counts:  ", rerun["result"]["counts"])

        rerun_task = client.get(f"/api/v1/tasks/{rerun['task_id']}").json()
        print("    rerun lineage: ", [
            (row["relation"], row["parent_id"])
            for row in rerun_task["lineage"]
            if row["child_type"] == "task"
        ])

        recursive = client.post(
            "/api/v1/decompose-tasks",
            json={
                "video_id": video_id,
                "pipeline_version": "video-pipeline-v1",
                "idempotency_key": "demo-video-recursive",
                "options": {"recursive": True, "max_depth": 2},
            },
        ).json()
        print("    recursive:     ", recursive["result"]["recursive_plan"])
        print("    child tasks:   ", recursive["result"].get("child_task_ids"))

        # --------------------------------------------------------------
        # 4. Duplicate memory write + review
        # --------------------------------------------------------------
        duplicate = client.post(
            "/api/v1/memory/write",
            json={
                "content": seed_content,
                "project_id": "project_demo",
                "canvas_id": "canvas_demo",
            },
        ).json()
        print("\n[4] duplicate write")
        print("    decision:      ", duplicate["dedup"]["decision"])
        print("    relation_id:   ", duplicate["dedup"]["relation_id"])
        print("    memory status: ", duplicate["memory"]["status"])
        relation_id = duplicate["dedup"]["relation_id"]
        if relation_id:
            reviewed = client.post(
                "/api/v1/dedup/review",
                json={
                    "relation_id": relation_id,
                    "decision": "keep",
                    "note": "demo 人工确认保留",
                },
            ).json()
            print("    review:        ", reviewed["reviewed_decision"])

        # --------------------------------------------------------------
        # 5. Memory admission / anti-pollution
        # --------------------------------------------------------------
        rejected = client.post(
            "/api/v1/memory/write", json={"content": "你好"}
        ).json()
        quarantined = client.post(
            "/api/v1/memory/write",
            json={
                "content": "项目设定：候选角色穿白色风衣，故事发生在清晨港口。",
                "metadata": {"confidence": 0.2},
            },
        ).json()
        print("\n[5] memory admission")
        print("    chitchat:      ", rejected["evaluation"]["decision"])
        print("    low confidence:", quarantined["evaluation"]["decision"],
              "candidate=", quarantined.get("candidate", {}).get("id"))
        metrics = client.get("/api/v1/memory/metrics/summary").json()
        print("    metrics:        ", {
            "write_rejection_rate": metrics["write_rejection_rate"],
            "quarantine_promotion_rate": metrics["quarantine_promotion_rate"],
            "conflict_rate": metrics["conflict_rate"],
            "user_deletion_rate": metrics["user_deletion_rate"],
        })

        # --------------------------------------------------------------
        # 6. V5-1 generation idempotency (same Idempotency-Key replays response)
        # --------------------------------------------------------------
        idem_headers = {"Idempotency-Key": "demo-generation-idem-1"}
        idem_payload = {
            "raw_prompt": raw_prompt,
            "project_id": "project_demo",
            "canvas_id": "canvas_demo",
        }
        idem_first = client.post(
            "/api/v1/generation/tasks", json=idem_payload, headers=idem_headers
        )
        assert idem_first.status_code == 200, idem_first.text
        idem_second = client.post(
            "/api/v1/generation/tasks", json=idem_payload, headers=idem_headers
        )
        assert idem_second.status_code == 200, idem_second.text
        assert idem_second.headers.get("Idempotency-Replayed") == "true"
        assert idem_second.json()["task_id"] == idem_first.json()["task_id"]
        assert idem_second.json() == idem_first.json()
        print("\n[6] generation idempotency")
        print("    task_id:        ", idem_first.json()["task_id"])
        print("    replayed header:", idem_second.headers.get("Idempotency-Replayed"))
        print("    same response:  ", idem_second.json() == idem_first.json())

    # --------------------------------------------------------------
    # 7. V5-1 queue task cancellation (in-process queue, no external broker)
    # --------------------------------------------------------------
    queue_data_dir = Path(tempfile.mkdtemp(prefix="memory-gateway-demo-queue-"))
    queue_settings = Settings(
        base_dir=PROJECT_ROOT,
        data_dir=queue_data_dir,
        db_path=queue_data_dir / "memory_gateway.db",
        object_dir=queue_data_dir / "objects",
        vector_path=queue_data_dir / "vectors.json",
        harness_dir=PROJECT_ROOT / "configs" / "harness",
        task_engine="queue",
        queue_workers=1,
        task_retry_max=0,
    )
    queue_app = create_app(queue_settings)
    with TestClient(queue_app) as queue_client:
        queue_container = queue_app.state.container
        queue_engine = queue_container.task_engine
        original_start = queue_engine.start
        queue_engine.stop()
        # Keep the submitted job queued so the demo is deterministic on fast machines.
        queue_engine.start = lambda: None
        try:
            queue_video = queue_client.post(
                "/api/v1/videos",
                json={
                    "uri": "mock://videos/demo-queue-cancel.mp4",
                    "filename": "demo-queue-cancel.mp4",
                },
            ).json()
            queued = queue_client.post(
                "/api/v1/decompose-tasks",
                json={
                    "video_id": queue_video["video_id"],
                    "idempotency_key": "demo-queue-cancel",
                    "options": {"project_id": "project_demo", "canvas_id": "canvas_demo"},
                },
            )
            assert queued.status_code == 200, queued.text
            queued_body = queued.json()
            assert queued_body["status"] == "queued"
            queued_task_id = queued_body["task_id"]
            cancelled = queue_client.post(f"/api/v1/tasks/{queued_task_id}/cancel")
            assert cancelled.status_code == 200, cancelled.text
            cancelled_body = cancelled.json()
            assert cancelled_body["status"] == "canceled"
            assert cancelled_body["previous_status"] == "queued"
            after_cancel = queue_client.get(f"/api/v1/tasks/{queued_task_id}").json()
            assert after_cancel["status"] == "canceled"
            replay_cancel = queue_client.post(f"/api/v1/tasks/{queued_task_id}/cancel")
            assert replay_cancel.status_code == 200
            assert replay_cancel.json()["idempotent_replay"] is True
            print("\n[7] queue task cancellation")
            print("    task_id:        ", queued_task_id)
            print("    before -> after:", queued_body["status"], "->", cancelled_body["status"])
            print("    GET task status:", after_cancel["status"])
            print("    replay cancel:  ", replay_cancel.json()["idempotent_replay"])
            print("    execution_mode: ", cancelled_body["execution_mode"])
        finally:
            queue_engine.start = original_start

    print("\n" + "=" * 78)
    print("Demo completed successfully.")
    print("All data used by this demo lives in the temporary directories above.")
    print("=" * 78)


if __name__ == "__main__":
    main()
