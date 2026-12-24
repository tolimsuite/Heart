from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_generation_preserves_raw_prompt_for_provider_by_default(client):
    raw_prompt = "生成一个雨夜上海街头，穿红色风衣的女孩撑伞走过霓虹灯，电影感，镜头缓慢推进，5秒，16:9"
    response = client.post(
        "/api/v1/generation/tasks",
        json={"raw_prompt": raw_prompt, "tenant_id": "tenant_demo", "user_id": "user_demo"},
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["status"] == "succeeded"
    enhanced = body["enhanced_prompt"]
    required_fields = {
        "subject",
        "scene",
        "action",
        "camera",
        "style",
        "lighting",
        "duration_ms",
        "aspect_ratio",
        "audio",
        "subtitles",
        "references",
        "negative_constraints",
    }
    assert required_fields.issubset(enhanced)
    assert enhanced["enhanced"] is True
    assert "音画不同步" in enhanced["negative_constraints"]
    assert body["provider_input"]["raw_prompt_passthrough"] is True
    assert body["provider_input"]["prompt_source"] == "user_raw"
    assert body["provider_input"]["prompt_sha256"] == _sha256(raw_prompt)
    assert len(body["provider_input"]["prompt_sha256"]) == 64
    assert {"text", "image", "audio", "video", "subtitle"}.issubset(
        body["quality_result"]["modality_scores"]
    )

    audit = client.get(f"/api/v1/tasks/{body['task_id']}/audit").json()
    actions = [event["action"] for event in audit["events"]]
    assert "prompt.parsed" in actions
    assert "prompt.enhanced.harnessed.validated" in actions
    assert "provider.call.started" in actions
    assert "quality.evaluated" in actions
    provider_event = next(
        event for event in audit["events"] if event["action"] == "provider.call.started"
    )
    assert provider_event["detail"]["raw_prompt_field_present"] is False
    assert provider_event["detail"]["prompt_sha256"] == _sha256(raw_prompt)


def test_generation_quality_gate_failure_is_not_disguised_as_success(client):
    response = client.post(
        "/api/v1/generation/tasks",
        json={
            "raw_prompt": "生成雨夜街头追逐视频，5秒，16:9，有环境声和字幕",
            "options": {"simulation_mode": "quality_fail"},
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["status"] == "failed_quality_gate"
    quality = body["quality_result"]
    assert quality["decision"] == "fail"
    assert quality["overall_score"] is not None
    assert quality["human_review_required"] is True
    assert set(["违和感", "错位", "音画不同步"]).issubset(
        set(quality["failure_modes"])
    )
    assert "retry_policy" in body
    assert body["retry_policy"]["max_attempts"] >= 1

    task = client.get(f"/api/v1/tasks/{body['task_id']}").json()
    assert task["status"] == "failed"
    assert task["generation"]["status"] == "failed_quality_gate"


def test_generation_can_opt_in_to_harness_prompt_enhancement(tmp_path: Path) -> None:
    settings = Settings(
        base_dir=PROJECT_ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=PROJECT_ROOT / "configs" / "harness",
        prompt_enhancement_enabled=True,
    )
    app = create_app(settings)
    raw_prompt = "雨夜街头，红衣女孩撑伞走过，5秒，16:9"
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": raw_prompt},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider_input"]["raw_prompt_passthrough"] is False
    assert body["provider_input"]["prompt_source"] == "harness_enhanced"
    assert body["provider_input"]["prompt_enhancement_enabled"] is True
    assert body["provider_input"]["prompt_sha256"] != _sha256(raw_prompt)
    assert "Seedance mock harness" in body["provider_input"]["prompt_preview"]
