from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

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


def test_offline_eval_run_compare_and_degradation(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        response = client.post(
            "/api/v1/eval/offline-runs",
            json={
                "tenant_id": "tenant_demo",
                "pipeline_version": "p1",
                "harness_version": "h1",
                "model_version": "m1",
                "prompt_template_version": "t1",
                "quality_gate_version": "q1",
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "succeeded"
        assert body["backend"] == "mock"
        assert body["degraded"] is False
        assert body["case_count"] == 4
        assert len(body["details"]) == 4
        metrics = body["metrics"]
        assert metrics["pass_rate"] == 0.5
        assert metrics["suspect_rate"] == 0.25
        assert metrics["fail_rate"] == 0.25
        assert metrics["failure_modes_distribution"]
        assert metrics["cross_modal_consistency_avg"] > 0
        assert "dedup_hit_rate" in metrics
        assert "dedup_false_positive_rate" in metrics
        assert "cost_placeholder" in metrics
        assert body["pipeline_version"] == "p1"
        assert body["harness_version"] == "h1"
        assert body["model_version"] == "m1"
        assert body["threshold_config"]["semantic_dedup_duplicate_threshold"] == 0.92
        run_id = body["run_id"]
        fetched = client.get(f"/api/v1/eval/offline-runs/{run_id}")
        assert fetched.status_code == 200
        assert fetched.json()["run_id"] == run_id

        candidate = client.post(
            "/api/v1/eval/offline-runs",
            json={
                "tenant_id": "tenant_demo",
                "model_version": "m2",
                "harness_version": "h2",
                "cases": [
                    {
                        "id": "bad_case",
                        "content": "模拟失败",
                        "provider_metadata": {"simulation_mode": "quality_fail"},
                        "prompt_schema": {"subject": "模拟失败"},
                    }
                ],
            },
        ).json()
        assert candidate["metrics"]["fail_rate"] == 1.0
        compare = client.get(
            "/api/v1/eval/compare",
            params={
                "baseline_run_id": run_id,
                "candidate_run_id": candidate["run_id"],
            },
        )
        assert compare.status_code == 200
        diff = compare.json()
        assert diff["regressed"] is True
        assert diff["regressions"]
        assert diff["metric_deltas"]["fail_rate"]["delta"] > 0
        assert "model_version" in diff["changed_versions"]

    degraded_dir = tmp_path / "degraded"
    missing = str(degraded_dir / "missing_dataset.json")
    with TestClient(
        create_app(
            _settings(
                degraded_dir,
                offline_eval_backend="api",
                offline_eval_base_url=None,
                offline_eval_api_key=None,
                offline_eval_dataset_path=missing,
            )
        )
    ) as client:
        health = client.get("/health").json()
        status = health["backends"]["offline_eval"]
        assert status["degraded"] is True
        assert status["reason"] == "missing_credentials:offline_eval"
        body = client.post("/api/v1/eval/offline-runs", json={}).json()
        assert body["degraded"] is True
        assert "missing_credentials:offline_eval" in body["degradation_reason"]
        assert "offline_eval_dataset_fallback" in body["degradation_reason"]
        assert body["backend"] == "mock"
        assert body["case_count"] == 4
        audit = client.app.state.container.db.fetchall(
            "SELECT action, status FROM audit_log WHERE action = 'eval.offline.run'"
        )
        assert audit and audit[-1]["status"] == "warning"


def test_calibration_disabled_then_explicit_apply(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        suggestions = client.get("/api/v1/calibration/suggestions").json()
        assert suggestions["enabled"] is False
        assert suggestions["count"] == 0
        apply = client.post("/api/v1/calibration/apply", json={})
        assert apply.status_code == 422
        assert client.app.state.container.db.fetchone(
            "SELECT COUNT(*) AS n FROM threshold_config"
        )["n"] == 0

    enabled_dir = tmp_path / "calibration"
    app = create_app(_settings(enabled_dir, threshold_calibration_enabled=True))
    with TestClient(app) as client:
        run = client.post("/api/v1/eval/offline-runs", json={}).json()
        assert run["calibration_suggestion"]["enabled"] is True
        suggestions = client.get(
            "/api/v1/calibration/suggestions", params={"refresh": "false"}
        ).json()
        assert suggestions["enabled"] is True
        assert suggestions["count"] >= 1
        latest = suggestions["latest"]
        assert latest["sample_count"] >= 4
        assert latest["status"] == "suggested"
        assert latest["baseline"]["semantic_dedup_duplicate_threshold"] == 0.92
        assert "semantic_dedup_duplicate_threshold" in latest["suggested"]
        assert "quality_pass_threshold" in latest["suggested"]
        assert "quality_suspect_threshold" in latest["suggested"]
        assert "failure_mode_weights" in latest["suggested"]
        assert latest["expected_impact"]["auto_applied"] is False
        container = client.app.state.container
        assert container.db.fetchone(
            "SELECT COUNT(*) AS n FROM threshold_config WHERE status = 'active'"
        )["n"] == 0
        # Suggestion alone does not change the running thresholds.
        assert container.settings.semantic_dedup_duplicate_threshold == 0.92

        applied = client.post(
            "/api/v1/calibration/apply",
            json={
                "calibration_id": latest["id"],
                "tenant_id": "tenant_demo",
                "reviewer": "qa-reviewer",
            },
        )
        assert applied.status_code == 200, applied.text
        applied_body = applied.json()
        assert applied_body["status"] == "applied"
        assert applied_body["applied_by"] == "qa-reviewer"
        assert applied_body["active_config"]["semantic_dedup_duplicate_threshold"] == 0.92
        assert container.db.fetchone(
            "SELECT COUNT(*) AS n FROM threshold_config WHERE status = 'active'"
        )["n"] == 1
        assert container.db.fetchall(
            "SELECT action FROM audit_log WHERE action = 'calibration.applied'"
        )
        after = client.get(
            "/api/v1/calibration/suggestions", params={"refresh": "false"}
        ).json()
        assert after["active_config"]["quality_pass_threshold"] == 0.8


def test_review_feedback_flow_quality_sample_memory_failure_stats(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        generated = client.post(
            "/api/v1/generation/tasks",
            json={
                "raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9",
                "options": {"simulation_mode": "quality_fail"},
            },
        ).json()
        assert generated["status"] == "failed_quality_gate"
        reviews = client.get(
            "/api/v1/quality/reviews",
            params={"tenant_id": "tenant_demo", "kind": "quality_evaluation"},
        ).json()
        assert reviews["count"] == 1
        item = reviews["items"][0]
        assert item["decision"] == "fail"
        decision = client.post(
            "/api/v1/quality/reviews",
            json={
                "tenant_id": "tenant_demo",
                "kind": "quality_evaluation",
                "item_id": item["id"],
                "decision": "pass",
                "reviewer": "qa-reviewer",
                "reason": "manual override: acceptable quality",
                "detail": {"confidence": 0.8},
            },
        )
        assert decision.status_code == 200, decision.text
        body = decision.json()
        assert body["previous_decision"] == "fail"
        assert body["new_decision"] == "pass"
        assert body["reviewer"] == "qa-reviewer"
        assert body["reason"]
        assert body["sample_id"]
        assert body["failure_modes_recorded"]
        container = client.app.state.container
        qrow = container.db.fetchone(
            "SELECT decision, reviewed_decision, reviewed_by, reviewed_at, review_note "
            "FROM quality_evaluation WHERE id = ?",
            (item["id"],),
        )
        assert qrow["decision"] == "fail"  # original record is preserved
        assert qrow["reviewed_decision"] == "pass"
        assert qrow["reviewed_by"] == "qa-reviewer"
        assert qrow["reviewed_at"]
        sample = container.db.fetchone(
            "SELECT * FROM offline_eval_sample WHERE id = ?", (body["sample_id"],)
        )
        assert sample["label"] == "pass"
        assert sample["label_source"] == "human_review"
        assert sample["source_type"] == "review:quality_evaluation"
        actions = client.get("/api/v1/quality/reviews/actions").json()
        assert actions["count"] == 1
        assert actions["items"][0]["previous_decision"] == "fail"
        assert actions["items"][0]["new_decision"] == "pass"
        stats = container.db.fetchall(
            "SELECT failure_mode, hit_count, retry_action FROM failure_mode_stat"
        )
        assert len(stats) == len(body["failure_modes_recorded"])
        assert all(int(row["hit_count"]) == 1 for row in stats)
        assert container.db.fetchall(
            "SELECT action FROM audit_log WHERE action = 'quality.review.decided'"
        )
        assert container.db.fetchone(
            "SELECT COUNT(*) AS n FROM memory_feedback WHERE tenant_id = 'tenant_demo'"
        )["n"] >= 1

        # A successful generation has real memories: review feedback must go
        # through the existing thresholded memory feedback mechanism.
        ok = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9"},
        ).json()
        assert ok["status"] == "succeeded"
        qrow_ok = container.db.fetchone(
            "SELECT id FROM quality_evaluation WHERE task_id = ? ORDER BY created_at DESC LIMIT 1",
            (ok["task_id"],),
        )
        ok_review = client.post(
            f"/api/v1/quality/reviews/{qrow_ok['id']}",
            params={
                "kind": "quality_evaluation",
                "tenant_id": "tenant_demo",
                "decision": "fail",
                "reviewer": "qa-reviewer",
            },
        )
        assert ok_review.status_code == 200, ok_review.text
        feedback = ok_review.json()["memory_feedback"]
        assert feedback is not None
        assert "adjusted_count" in feedback
        feedback_row = container.db.fetchone(
            "SELECT feedback FROM memory_feedback WHERE task_id = ? ORDER BY created_at DESC LIMIT 1",
            (ok["task_id"],),
        )
        assert feedback_row and feedback_row["feedback"] == "rejected"

        # Re-reviewing increments failure-mode hit stats rather than deleting.
        second = client.post(
            "/api/v1/quality/reviews",
            json={
                "tenant_id": "tenant_demo",
                "kind": "quality_evaluation",
                "item_id": item["id"],
                "decision": "fail",
                "reviewer": "qa-reviewer",
            },
        ).json()
        assert second["previous_decision"] == "pass"
        hits = container.db.fetchone(
            "SELECT MAX(hit_count) AS n FROM failure_mode_stat"
        )["n"]
        assert hits == 2
        metrics = client.get("/metrics").json()
        assert metrics["review_feedback"]["actions"] >= 2
        assert metrics["review_feedback"]["failure_mode_hits"] >= 2
        assert metrics["offline_eval"]["labeled_samples"] >= 2


def test_shadow_eval_default_off_explicit_and_rate_without_response_change(tmp_path: Path) -> None:
    prompt = "雨夜上海街头，红色风衣女孩，5秒，16:9"
    with TestClient(create_app(_settings(tmp_path))) as client:
        response = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": prompt, "options": {"shadow_eval": True}},
        ).json()
        assert "shadow_eval" not in response
        assert client.get("/api/v1/eval/shadow").json()["count"] == 0
        assert client.get("/metrics").json()["shadow_eval"]["records"] == 0

    explicit_dir = tmp_path / "explicit"
    with TestClient(
        create_app(
            _settings(
                explicit_dir,
                shadow_eval_enabled=True,
                shadow_eval_sample_rate=0.0,
            )
        )
    ) as client:
        response = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": prompt, "options": {"shadow_eval": True}},
        ).json()
        assert response["status"] == "succeeded"
        assert response["quality_result"]["decision"] == "pass"
        assert response["provider_input"]["raw_prompt_passthrough"] is False
        assert "shadow_eval" not in response
        records = client.get("/api/v1/eval/shadow").json()
        assert records["count"] == 1
        record = records["items"][0]
        assert record["reason"] == "explicit"
        assert record["task_id"] == response["task_id"]
        assert record["primary_decision"] == "pass"
        assert record["shadow_decision"] == "pass"
        assert record["shadow_score"] is not None
        assert client.get("/metrics").json()["shadow_eval"]["records"] == 1
        audit = client.app.state.container.db.fetchall(
            "SELECT action, detail_json FROM audit_log WHERE action = 'shadow.eval.recorded'"
        )
        assert len(audit) == 1
        # No explicit marker and sample_rate=0 -> no shadow record.
        client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": prompt},
        )
        assert client.get("/api/v1/eval/shadow").json()["count"] == 1

    sampled_dir = tmp_path / "sampled"
    with TestClient(
        create_app(
            _settings(
                sampled_dir,
                shadow_eval_enabled=True,
                shadow_eval_sample_rate=1.0,
            )
        )
    ) as client:
        response = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": prompt},
        ).json()
        assert response["status"] == "succeeded"
        assert "shadow_eval" not in response
        records = client.get(
            "/api/v1/eval/shadow", params={"task_id": response["task_id"]}
        ).json()
        assert records["count"] == 1
        assert records["items"][0]["reason"] == "sampled"
