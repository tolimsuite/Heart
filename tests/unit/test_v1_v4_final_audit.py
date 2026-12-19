from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.capabilities.generation.orchestration.provider_callbacks import ProviderCallbackService
from app.capabilities.governance.storage.tiering import StorageTieringService
from app.core.config.settings import Settings
from app.infrastructure.persistence.database import Database
from app.infrastructure.persistence.postgres import translate_sql
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "audit.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def test_api_key_bootstrap_only_first_and_plaintext_only_once(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path, api_key_auth_enabled=True))) as client:
        first = client.post("/api/v1/api-keys", json={"name": "first", "role": "admin"})
        assert first.status_code == 200, first.text
        body = first.json()
        raw = body["api_key"]
        assert raw.startswith("mgw_")
        second = client.post("/api/v1/api-keys", json={"name": "second", "role": "admin"})
        assert second.status_code == 401
        assert second.json()["error"]["code"] == "missing_api_key"
        key_headers = {"X-API-Key": raw}
        listed = client.get("/api/v1/api-keys", headers=key_headers).json()
        assert listed["count"] == 1
        assert raw not in json.dumps(listed)
        assert "key_hash" not in json.dumps(listed)
        rotated = client.post(
            f"/api/v1/api-keys/{body['id']}/rotate", headers=key_headers
        )
        assert rotated.status_code == 200, rotated.text
        rotated_body = rotated.json()
        assert rotated_body["api_key"].startswith("mgw_")
        assert rotated_body["api_key"] != raw
        assert client.get("/api/v1/eval/shadow", headers=key_headers).status_code == 401
        db = client.app.state.container.db
        assert raw not in str([dict(row) for row in db.fetchall("SELECT * FROM api_key")])


def test_provider_callback_exempt_from_tenant_auth_and_sanitizes_payload(tmp_path: Path) -> None:
    secret = "unit-callback-signing-secret"
    with TestClient(
        create_app(
            _settings(
                tmp_path,
                auth_enabled=True,
                api_key_auth_enabled=True,
                rbac_enabled=True,
                callback_signing_secret=secret,
            )
        )
    ) as client:
        payload = {
            "event_id": "evt-callback-audit-1",
            "task_id": "task_callback_audit",
            "tenant_id": "tenant_callback",
            "status": "succeeded",
            "raw_prompt": "do not persist this raw prompt",
            "api_key": "mgw_do_not_store",
            "secret": "do not store this secret",
            "data": {"nested": "ok"},
        }
        canonical = ProviderCallbackService._canonical(payload)
        signature = hmac.new(
            secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        headers = {"X-Provider-Signature": signature}
        first = client.post("/api/v1/provider-callbacks/seedance", headers=headers, json=payload)
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert first_body["duplicate"] is False
        assert first_body["signature_verified"] is True
        second = client.post("/api/v1/provider-callbacks/seedance", headers=headers, json=payload)
        assert second.status_code == 200, second.text
        assert second.json()["duplicate"] is True
        db = client.app.state.container.db
        receipt = db.fetchone(
            "SELECT payload_json FROM provider_callback_receipt WHERE event_id = ?",
            ("evt-callback-audit-1",),
        )
        stored = receipt["payload_json"]
        assert "raw_prompt" not in stored
        assert "mgw_do_not_store" not in stored
        assert "do not store this secret" not in stored
        audit_dump = json.dumps(
            [dict(row) for row in db.fetchall("SELECT detail_json FROM audit_log WHERE action = 'provider.callback.accepted'")],
            ensure_ascii=False,
        )
        assert "raw_prompt" not in audit_dump
        assert "do not store this secret" not in audit_dump
        assert "mgw_do_not_store" not in audit_dump
        bad = client.post(
            "/api/v1/provider-callbacks/seedance",
            headers={"X-Provider-Signature": "bad"},
            json={**payload, "event_id": "evt-callback-audit-2"},
        )
        assert bad.status_code == 401
        assert bad.json()["error"]["code"] == "callback_signature_invalid"


def test_health_and_metrics_expose_degraded_backends_and_counts(tmp_path: Path) -> None:
    with TestClient(
        create_app(
            _settings(
                tmp_path,
                event_bus_backend="redis",
                redis_url=None,
                knowledge_graph_enabled=True,
                knowledge_graph_backend="graphiti",
                virus_scan_enabled=True,
                virus_scan_backend="clamav",
                offline_eval_backend="vlmeval",
                kms_backend="vault",
            )
        )
    ) as client:
        health = client.get("/health").json()
        assert health["degraded"] is True
        expected = ("event_bus", "knowledge_graph", "virus_scan", "offline_eval", "kms")
        for name in expected:
            assert name in health["backends"], name
            assert health["backends"][name]["degraded"] is True, name
            assert health["backends"][name]["reason"], name
        metrics = client.get("/metrics").json()
        for key in (
            "offline_eval", "calibration", "review_feedback", "reviews", "shadow_eval",
            "events", "webhooks", "policies", "storage_tiering", "knowledge_graph",
            "billing_usage", "api_keys",
        ):
            assert key in metrics, key


def test_global_policy_activation_requires_admin_and_isolation(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path, rbac_enabled=False))) as client:
        denied = client.post(
            "/api/v1/policies/dedup/activate",
            headers={"X-Role": "editor"},
            json={
                "scope": "global",
                "version": "global-2",
                "config": {"semantic_duplicate_threshold": 0.93},
            },
        )
        assert denied.status_code == 403
        allowed = client.post(
            "/api/v1/policies/dedup/activate",
            headers={"X-Role": "admin"},
            json={
                "scope": "global",
                "version": "global-2",
                "config": {"semantic_duplicate_threshold": 0.93},
            },
        )
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["version"] == "global-2"
        other = client.get(
            "/api/v1/policies/dedup", headers={"X-Tenant-Id": "tenant_b"}
        ).json()
        assert other["version"] == "global-2"
        assert other["config"]["semantic_duplicate_threshold"] == 0.93
        tenant_override = client.post(
            "/api/v1/policies/dedup/activate",
            json={
                "tenant_id": "tenant_b",
                "version": "tenant-b-3",
                "config": {"semantic_duplicate_threshold": 0.9},
            },
            headers={"X-Tenant-Id": "tenant_b"},
        )
        assert tenant_override.status_code == 200, tenant_override.text
        assert client.get(
            "/api/v1/policies/dedup", headers={"X-Tenant-Id": "tenant_b"}
        ).json()["config"]["semantic_duplicate_threshold"] == 0.9
        assert client.get("/api/v1/policies/dedup").json()["config"]["semantic_duplicate_threshold"] == 0.93
        cross = client.post(
            "/api/v1/policies/dedup/activate",
            headers={"X-Tenant-Id": "tenant_demo"},
            json={"tenant_id": "tenant_b", "version": "x", "config": {"semantic_duplicate_threshold": 0.8}},
        )
        assert cross.status_code == 403


def test_storage_tiering_failure_does_not_modify_hot_rows(tmp_path: Path) -> None:
    db = Database(tmp_path / "tiering_fail.sqlite")
    db.init_schema()
    db.execute(
        "INSERT INTO task_run (id, tenant_id, user_id, task_type, status, created_at) "
        "VALUES ('task_old', 'tenant_demo', 'user_demo', 'generation', 'succeeded', '2000-01-01T00:00:00+00:00')"
    )
    service = StorageTieringService(
        db,
        _settings(
            tmp_path,
            storage_tiering_enabled=True,
            storage_cold_after_days=1,
        ),
    )
    original_execute = db.execute

    def failing_execute(sql, params=()):
        if "INSERT INTO storage_archive" in sql:
            raise RuntimeError("simulated_archive_failure")
        return original_execute(sql, params)

    db.execute = failing_execute  # type: ignore[method-assign]
    result = service.run(tenant_id="tenant_demo", dry_run=False)
    assert result["enabled"] is True
    assert result["executed"] is True
    assert result["degraded"] is True
    assert result["errors"]
    row = db.fetchone("SELECT storage_tier FROM task_run WHERE id = 'task_old'")
    assert row["storage_tier"] == "hot"
    assert db.fetchone("SELECT COUNT(*) AS n FROM storage_archive")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) AS n FROM task_run WHERE id = 'task_old'")["n"] == 1


def test_postgres_sql_translation_and_no_sqlite_only_pragma_in_storage(tmp_path: Path) -> None:
    assert translate_sql("SELECT * FROM x WHERE a = ? AND b = ?") == "SELECT * FROM x WHERE a = %s AND b = %s"
    translated = translate_sql(
        "INSERT OR IGNORE INTO task_run (id, tenant_id) VALUES (?, ?)"
    )
    assert "INSERT INTO task_run" in translated
    assert "ON CONFLICT DO NOTHING" in translated
    assert "CURRENT_TIMESTAMP" in translate_sql("INSERT INTO x VALUES (datetime('now'))")

    class _NoPragmaDB:
        def fetchall(self, sql, params=()):
            if "PRAGMA" in sql:
                raise AssertionError("SQLite-only PRAGMA must not run in portable storage tiering")
            return []

        def fetchone(self, sql, params=()):
            return {"id": "run_1"}

        def execute(self, sql, params=()):
            return None

    service = StorageTieringService(
        _NoPragmaDB(),
        _settings(tmp_path, storage_tiering_enabled=True),
    )
    result = service.run(tenant_id="tenant_demo", dry_run=True)
    assert result["enabled"] is True
    assert result["counts"]["task_run"] == 0
