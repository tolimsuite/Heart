from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENDPOINT = "/api/v1/admin/integration/righthand"


def _settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    values = dict(
        base_dir=PROJECT_ROOT,
        data_dir=data,
        db_path=data / "memory_gateway.db",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=PROJECT_ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def _sign_admin_session(app, client: TestClient) -> None:
    token = app.state.container.brainid_oidc._issue_session(
        {
            "sub": "brainid-admin-1",
            "username": "admin",
            "name": "Admin",
            "email": "admin@example.test",
            "usertype": "admin",
        }
    )
    client.cookies.set("heart_admin_session", token)


def _checks_by_key(payload: dict) -> dict[str, dict]:
    return {item["key"]: item for item in payload["checks"]}


def test_integration_endpoint_requires_admin_and_never_leaks_token(tmp_path: Path) -> None:
    service_token = "rh-integration-secret-token-value"
    settings = _settings(
        tmp_path,
        auth_enabled=True,
        service_token=service_token,
        admin_session_secret="admin-session-secret",
        service_token_allowed_tenants="tenant_demo, right-hand",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        missing = client.get(ENDPOINT)
        assert missing.status_code == 401
        assert missing.json()["error"]["code"] == "auth_required"

        denied = client.get(
            ENDPOINT, headers={"Authorization": f"Bearer {service_token}"}
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "admin_required"

        denied_scoped = client.get(
            ENDPOINT,
            headers={
                "Authorization": f"Bearer {service_token}",
                "X-Tenant-Id": "right-hand",
            },
        )
        assert denied_scoped.status_code == 403
        assert denied_scoped.json()["error"]["code"] == "admin_required"

        _sign_admin_session(app, client)
        response = client.get(ENDPOINT)
        assert response.status_code == 200
        assert service_token not in response.text
        body = response.json()
        assert body["read_only"] is True
        assert body["recent_calls_limit"] == 20
        assert body["recent_calls"] == []
        assert body["top_errors"] == []
        assert body["queue"]["queued"] == 0
        assert body["queue"]["running"] == 0
        assert body["queue"]["polling"] == 0

        consumer = body["consumer"]
        assert consumer["name"] == "RightHand"
        assert consumer["service_token_configured"] is True
        expected = hashlib.sha256(service_token.encode("utf-8")).hexdigest()[:12]
        assert consumer["service_token_fingerprint"] == f"sha256:{expected}"
        assert service_token not in json.dumps(consumer)
        assert consumer["allowed_tenants"] == ["tenant_demo", "right-hand"]
        assert consumer["default_tenant"] == "tenant_demo"
        assert consumer["auth_enabled"] is True

        checks = _checks_by_key(body)
        assert set(checks) >= {
            "health",
            "task_engine",
            "scheduler_enabled",
            "task_timeout_ms",
            "registry",
        }
        assert all(set(item) == {"key", "ok", "value", "details"} for item in body["checks"])
        assert checks["task_engine"]["ok"] is False
        assert checks["task_engine"]["value"] == "synchronous"
        assert checks["scheduler_enabled"]["ok"] is False
        assert checks["scheduler_enabled"]["value"] is False
        assert checks["task_timeout_ms"]["ok"] is False
        assert checks["task_timeout_ms"]["value"] == 60_000
        assert checks["task_timeout_ms"]["details"]["tokenhub_poll_timeout_ms"] == 1_800_000
        assert checks["registry"]["value"]["count"] > 0
        assert checks["registry"]["value"]["version"]
        assert service_token not in response.text

        limited = client.get(ENDPOINT, params={"limit": 5})
        assert limited.status_code == 200
        assert limited.json()["recent_calls_limit"] == 5
        assert client.get(ENDPOINT, params={"limit": 0}).status_code == 422
        assert client.get(ENDPOINT, params={"limit": 101}).status_code == 422


def test_integration_checks_follow_settings(tmp_path: Path) -> None:
    app = create_app(
        _settings(
            tmp_path,
            auth_enabled=True,
            service_token="rh-service-token",
            admin_session_secret="admin-session-secret",
            default_tenant_id="right-hand",
            service_token_allowed_tenants="right-hand",
            task_engine="durable",
            scheduler_enabled=True,
            task_timeout_ms=900_000,
            tokenhub_poll_timeout_ms=800_000,
        )
    )
    with TestClient(app) as client:
        _sign_admin_session(app, client)
        response = client.get(ENDPOINT)
        assert response.status_code == 200
        checks = _checks_by_key(response.json())
        assert checks["auth_enabled"]["ok"] is True
        assert checks["service_token_configured"]["ok"] is True
        assert checks["service_token_configured"]["value"] == "configured"
        assert checks["default_tenant"]["ok"] is True
        assert checks["default_tenant"]["value"] == "right-hand"
        assert checks["allowed_tenants"]["ok"] is True
        assert checks["allowed_tenants"]["value"] == ["right-hand"]
        assert checks["task_engine"]["ok"] is True
        assert checks["task_engine"]["value"] == "durable"
        assert checks["scheduler_enabled"]["ok"] is True
        assert checks["task_timeout_ms"]["ok"] is True
        assert checks["task_timeout_ms"]["value"] == 900_000
        assert checks["task_timeout_ms"]["details"]["covers_poll_timeout"] is True
        assert checks["registry"]["ok"] is True
        assert checks["health"]["ok"] is True


def test_integration_queue_calls_and_top_errors_reflect_database(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        db = app.state.container.db
        now = datetime.now(timezone.utc)
        moment = lambda minutes: (now - timedelta(minutes=minutes)).isoformat(
            timespec="milliseconds"
        )

        # newest: structured provider error, Heart routing provides route_key/model
        created_c = moment(1)
        db.execute(
            "INSERT INTO task_run (id, tenant_id, user_id, task_type, status, output_json, "
            "error, created_at, started_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "task_recent_c", "tenant_demo", "user_demo", "video", "failed",
                json.dumps({"trace_id": "trace_c", "status": "failed", "error": {"error": {
                    "code": "provider_job_failed"}}}),
                None, created_c, created_c, created_c,
            ),
        )
        db.execute(
            "INSERT INTO generation_task (task_id, tenant_id, user_id, raw_prompt, "
            "enhanced_prompt_json, model_version, provider, routing_json, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "task_recent_c", "tenant_demo", "user_demo", "prompt", "{}",
                "minimax-video-h3", "tencent",
                json.dumps({
                    "route_target_provider": "tencent",
                    "route_target_model": "minimax-video-h3",
                }),
                "succeeded", created_c,
            ),
        )

        # second: plain error text maps to a deterministic http_<status> code;
        # trace_id is only present in audit_log for this legacy row
        created_b = moment(2)
        db.execute(
            "INSERT INTO task_run (id, tenant_id, user_id, task_type, status, output_json, "
            "error, created_at, started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "task_recent_b", "tenant_demo", "user_demo", "video", "failed", "{}",
                "tencent HTTP status 402", created_b, created_b,
            ),
        )
        db.execute(
            "INSERT INTO audit_log (id, tenant_id, user_id, trace_id, action, resource_type, "
            "resource_id, status, detail_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "audit_recent_b", "tenant_demo", "user_demo", "trace_audit_b",
                "gateway.request.accepted", "task", "task_recent_b", "ok", "{}", created_b,
            ),
        )

        # third: succeeded with a measurable duration and trace in output_json
        created_a = moment(3)
        started_a = (now - timedelta(minutes=3)).isoformat(timespec="milliseconds")
        finished_a = (now - timedelta(minutes=3) + timedelta(milliseconds=1500)).isoformat(
            timespec="milliseconds"
        )
        db.execute(
            "INSERT INTO task_run (id, tenant_id, user_id, task_type, status, output_json, "
            "created_at, started_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "task_recent_a", "tenant_demo", "user_demo", "video", "succeeded",
                json.dumps({"trace_id": "trace_a", "status": "succeeded"}),
                created_a, started_a, finished_a,
            ),
        )

        # fourth: another provider_job_failed so top_errors has a real count > 1
        created_d = moment(4)
        db.execute(
            "INSERT INTO task_run (id, tenant_id, user_id, task_type, status, output_json, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "task_recent_d", "tenant_demo", "user_demo", "video", "failed",
                json.dumps({"error": {"error": {"code": "provider_job_failed"}}}),
                created_d,
            ),
        )

        for index, state in enumerate(
            ["queued", "queued", "leased", "polling", "polling", "polling", "completed", "failed"]
        ):
            db.execute(
                "INSERT INTO task_queue_job (task_id, job_type, payload_json, state, "
                "attempts, max_attempts, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (f"job_{index}", "generation", "{}", state, 0, 3, created_a, created_a),
            )

        response = client.get(ENDPOINT, params={"limit": 2})
        assert response.status_code == 200
        body = response.json()
        assert body["recent_calls_limit"] == 2
        assert [call["task_id"] for call in body["recent_calls"]] == [
            "task_recent_c",
            "task_recent_b",
        ]
        newest = body["recent_calls"][0]
        assert newest["trace_id"] == "trace_c"
        assert newest["route_key"] == "tencent:minimax-video-h3"
        assert newest["model"] == "minimax-video-h3"
        assert newest["status"] == "failed"
        assert newest["duration_ms"] == 0
        assert newest["error_code"] == "provider_job_failed"
        assert set(newest) >= {
            "time", "trace_id", "task_id", "route_key", "model", "status",
            "duration_ms", "error_code",
        }
        second = body["recent_calls"][1]
        assert second["trace_id"] == "trace_audit_b"
        assert second["error_code"] == "http_402"
        assert second["duration_ms"] is None
        assert second["route_key"] is None

        full = client.get(ENDPOINT, params={"limit": 100}).json()
        by_id = {call["task_id"]: call for call in full["recent_calls"]}
        assert len(full["recent_calls"]) == 4
        assert by_id["task_recent_a"]["duration_ms"] == 1500
        assert by_id["task_recent_a"]["trace_id"] == "trace_a"
        assert by_id["task_recent_a"]["error_code"] is None
        assert by_id["task_recent_a"]["status"] == "succeeded"
        assert by_id["task_recent_d"]["error_code"] == "provider_job_failed"

        queue = full["queue"]
        assert queue["available"] is True
        assert queue["queued"] == 2
        assert queue["running"] == 1
        assert queue["polling"] == 3
        assert queue["total"] == 8
        assert queue["state_counts"]["leased"] == 1
        assert queue["state_mapping"] == {
            "queued": "queued",
            "running": "leased",
            "polling": "polling",
        }

        top_errors = full["top_errors"]
        assert len(top_errors) <= 5
        assert top_errors[0]["error_code"] == "provider_job_failed"
        assert top_errors[0]["count"] == 2
        assert top_errors[1]["error_code"] == "http_402"
        assert top_errors[1]["count"] == 1
        assert full["top_errors_window"]["hours"] == 24
        assert full["top_errors_window"]["available"] is True
        assert full["data_status"]["recent_calls_available"] is True


def test_integration_each_check_reports_settings_when_values_change(tmp_path: Path) -> None:
    app = create_app(
        _settings(
            tmp_path,
            task_engine="synchronous",
            scheduler_enabled=False,
            task_timeout_ms=60_000,
            tokenhub_poll_timeout_ms=1_800_000,
            default_tenant_id="tenant_demo",
            service_token_allowed_tenants="",
        )
    )
    with TestClient(app) as client:
        response = client.get(ENDPOINT)
        assert response.status_code == 200
        checks = _checks_by_key(response.json())
        assert checks["task_engine"]["ok"] is False
        assert checks["scheduler_enabled"]["ok"] is False
        assert checks["task_timeout_ms"]["ok"] is False
        assert checks["default_tenant"]["ok"] is False
        assert checks["allowed_tenants"]["ok"] is False
        assert checks["allowed_tenants"]["value"] == []
        assert checks["service_token_configured"]["ok"] is False
        assert checks["service_token_configured"]["value"] == "missing"
        assert checks["service_token_configured"]["details"]["fingerprint"] is None
        assert checks["auth_enabled"]["ok"] is False
