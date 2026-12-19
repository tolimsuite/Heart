from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]
HA = {"X-Tenant-Id": "tenant_a", "X-User-Id": "user_a"}
HB = {"X-Tenant-Id": "tenant_b", "X-User-Id": "user_b"}
PROMPT = "雨夜上海街头，红色风衣女孩，5秒，16:9"
RICH_MEMORY = (
    "项目设定：麒麟计划的主角是穿红色风衣的女孩，"
    "故事发生在雨夜上海街头，视觉风格是电影感霓虹，属于租户A私有项目设定。"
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


def test_tenant_isolation_across_resources(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        gen_a = client.post(
            "/api/v1/generation/tasks", headers=HA, json={"raw_prompt": PROMPT}
        ).json()
        assert gen_a["status"] == "succeeded"
        task_a = gen_a["task_id"]
        assert client.get(f"/api/v1/tasks/{task_a}", headers=HA).status_code == 200
        assert client.get(f"/api/v1/tasks/{task_a}", headers=HB).status_code == 404
        assert client.get(f"/api/v1/tasks/{task_a}/audit", headers=HB).status_code == 404
        # conflicting explicit tenant claims are rejected, not overwritten
        assert client.post(
            "/api/v1/generation/tasks",
            headers=HA,
            json={"raw_prompt": PROMPT, "tenant_id": "tenant_b"},
        ).status_code == 403

        # memory: cross-tenant read/patch/delete/search denied
        first_memory = client.post(
            "/api/v1/memory/write",
            headers=HA,
            json={"content": RICH_MEMORY, "scope": "project"},
        )
        assert first_memory.status_code == 200, first_memory.text
        first_body = first_memory.json()
        assert first_body["written"] is True
        mem_id = first_body["memory"]["id"]
        assert first_body["memory"]["tenant_id"] == "tenant_a"
        assert client.get(f"/api/v1/memory/{mem_id}", headers=HB).status_code == 404
        assert client.get(f"/api/v1/memory/{mem_id}/lineage", headers=HB).status_code == 404
        assert client.patch(
            f"/api/v1/memory/{mem_id}", headers=HB, json={"content": "hijack"}
        ).status_code == 404
        assert client.delete(f"/api/v1/memory/{mem_id}", headers=HB).status_code == 404
        assert client.post(
            "/api/v1/memory/search", headers=HB, json={"query": "麒麟计划"}
        ).json()["count"] == 0
        assert client.get(f"/api/v1/memory/{mem_id}", headers=HA).status_code == 200
        assert client.post(
            "/api/v1/memory/write",
            headers={**HA, "X-Project-Id": "project_a"},
            json={"content": RICH_MEMORY, "project_id": "project_b"},
        ).status_code == 403

        # duplicate write creates a dedup relation; other tenant cannot review it
        duplicate = client.post(
            "/api/v1/memory/write",
            headers=HA,
            json={"content": RICH_MEMORY, "scope": "project"},
        ).json()
        relation_id = (duplicate.get("dedup") or {}).get("relation_id")
        assert relation_id
        assert client.post(
            "/api/v1/dedup/review",
            headers=HB,
            json={"relation_id": relation_id, "decision": "keep"},
        ).status_code == 404

        # quality review item and decision isolation
        failed = client.post(
            "/api/v1/generation/tasks",
            headers=HA,
            json={"raw_prompt": PROMPT, "options": {"simulation_mode": "quality_fail"}},
        ).json()
        assert failed["status"] == "failed_quality_gate"
        reviews_a = client.get(
            "/api/v1/quality/reviews",
            headers=HA,
            params={"kind": "quality_evaluation"},
        ).json()
        assert reviews_a["count"] >= 1
        review_id = reviews_a["items"][0]["id"]
        assert client.get(
            "/api/v1/quality/reviews",
            headers=HB,
            params={"kind": "quality_evaluation"},
        ).json()["count"] == 0
        assert client.post(
            "/api/v1/quality/reviews",
            headers=HB,
            json={
                "kind": "quality_evaluation",
                "item_id": review_id,
                "decision": "pass",
            },
        ).status_code == 404

        # offline eval run isolation
        run_a = client.post(
            "/api/v1/eval/offline-runs", headers=HA, json={}
        ).json()
        assert run_a["tenant_id"] == "tenant_a"
        assert client.get(
            f"/api/v1/eval/offline-runs/{run_a['run_id']}", headers=HB
        ).status_code == 404
        assert client.get(
            "/api/v1/eval/offline-runs", headers=HB
        ).json()["count"] == 0
        assert client.get(
            "/api/v1/eval/compare",
            headers=HB,
            params={
                "baseline_run_id": run_a["run_id"],
                "candidate_run_id": run_a["run_id"],
            },
        ).status_code == 404
        assert client.get(
            "/api/v1/calibration/suggestions", headers=HB
        ).json()["count"] == 0

        # harness profile tenant isolation
        profiles = client.get("/api/v1/harness/profiles").json()["items"]
        if profiles:
            copied = dict(profiles[0])
            copied.update(
                {
                    "id": "harness_tenant_a_private",
                    "version": "tenant-a-private-v1",
                    "harness_version": "tenant-a-private-v1",
                    "tenant_id": "tenant_a",
                    "scope_type": "tenant",
                    "status": "active",
                    "is_active": True,
                }
            )
            created = client.post(
                "/api/v1/harness/profiles", headers=HA, json=copied
            )
            assert created.status_code == 200, created.text
            profile_id = created.json().get("id") or copied["id"]
            assert client.get(
                f"/api/v1/harness/profiles/{profile_id}", headers=HB
            ).status_code == 404
            visible_b = [
                item["id"]
                for item in client.get(
                    "/api/v1/harness/profiles", headers=HB
                ).json()["items"]
            ]
            assert profile_id not in visible_b
            assert client.post(
                f"/api/v1/harness/profiles/{profile_id}/activate", headers=HB
            ).status_code == 404

        # quota/usage/billing isolation
        assert client.get(
            "/api/v1/tenants/tenant_a/usage", headers=HB
        ).status_code == 403
        usage_a = client.get(
            "/api/v1/tenants/tenant_a/usage", headers=HA
        ).json()
        assert usage_a["usage"]["calls"] >= 1
        usage_b = client.get(
            "/api/v1/tenants/tenant_b/usage", headers=HB
        ).json()
        assert usage_b["usage"]["calls"] == 0
        assert client.get(
            "/api/v1/billing/costs", headers=HB, params={"group_by": "tenant"}
        ).json()["count"] == 0
        # API key created by tenant A is not listed for tenant B
        key_a = client.post(
            "/api/v1/api-keys", headers=HA, json={"name": "a-key", "role": "admin"}
        ).json()
        assert client.get("/api/v1/api-keys", headers=HB).json()["count"] == 0
        assert client.get("/api/v1/api-keys", headers=HA).json()["count"] == 1
        assert key_a["tenant_id"] == "tenant_a"


def test_api_key_bootstrap_hash_auth_revoke_and_rbac(tmp_path: Path) -> None:
    app = create_app(
        _settings(
            tmp_path,
            api_key_auth_enabled=True,
            rbac_enabled=True,
        )
    )
    with TestClient(app) as client:
        # First key can bootstrap when no key exists yet.
        missing = client.get("/api/v1/eval/shadow")
        assert missing.status_code == 401
        created = client.post(
            "/api/v1/api-keys",
            json={"name": "admin-key", "role": "admin"},
        )
        assert created.status_code == 200, created.text
        admin = created.json()
        admin_key = admin["api_key"]
        assert admin_key.startswith("mgw_")
        assert admin["key_prefix"] == admin_key[:14]
        db = client.app.state.container.db
        row = db.fetchone("SELECT * FROM api_key WHERE id = ?", (admin["id"],))
        assert row["key_hash"] == __import__("hashlib").sha256(
            admin_key.encode("utf-8")
        ).hexdigest()
        assert row["key_hash"] != admin_key
        assert admin_key not in str(row)
        listed = client.get(
            "/api/v1/api-keys", headers={"X-API-Key": admin_key}
        ).json()
        assert listed["count"] == 1
        assert admin_key not in json.dumps(listed)
        assert "key_hash" not in json.dumps(listed)

        admin_headers = {"X-API-Key": admin_key}
        viewer_created = client.post(
            "/api/v1/api-keys",
            headers=admin_headers,
            json={"name": "viewer-key", "role": "viewer"},
        )
        assert viewer_created.status_code == 200, viewer_created.text
        viewer_key = viewer_created.json()["api_key"]
        viewer_headers = {"X-API-Key": viewer_key}

        # Invalid / missing keys fail without leaking details.
        invalid = client.get(
            "/api/v1/eval/shadow", headers={"X-API-Key": "mgw_invalid"}
        )
        assert invalid.status_code == 401
        assert invalid.json()["error"]["code"] == "invalid_api_key"
        assert "mgw_invalid" not in invalid.text

        # Viewer has read permission but cannot submit generation or manage keys.
        assert client.get(
            "/api/v1/eval/shadow", headers=viewer_headers
        ).status_code == 200
        forbidden = client.post(
            "/api/v1/generation/tasks",
            headers=viewer_headers,
            json={"raw_prompt": PROMPT},
        )
        assert forbidden.status_code == 403
        assert client.get(
            "/api/v1/api-keys", headers=viewer_headers
        ).status_code == 403

        # Admin key can submit; the bound tenant is injected into the body.
        ok = client.post(
            "/api/v1/generation/tasks",
            headers=admin_headers,
            json={"raw_prompt": PROMPT},
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["status"] == "succeeded"
        conflict = client.post(
            "/api/v1/generation/tasks",
            headers={**admin_headers, "X-Tenant-Id": "tenant_b"},
            json={"raw_prompt": PROMPT},
        )
        assert conflict.status_code == 403

        # Revocation invalidates auth immediately.
        revoked = client.delete(
            f"/api/v1/api-keys/{viewer_created.json()['id']}",
            headers=admin_headers,
        )
        assert revoked.status_code == 200
        assert revoked.json()["status"] == "revoked"
        assert client.get(
            "/api/v1/eval/shadow", headers=viewer_headers
        ).status_code == 401
        # Admin key still works.
        assert client.get(
            "/api/v1/eval/shadow", headers=admin_headers
        ).status_code == 200

        audits = db.fetchall(
            "SELECT action, detail_json FROM audit_log WHERE action LIKE 'api_key.%' OR action = 'rbac.denied'"
        )
        actions = {item["action"] for item in audits}
        assert "api_key.created" in actions
        assert "api_key.revoked" in actions
        assert "rbac.denied" in actions
        dump = json.dumps([dict(item) for item in audits], ensure_ascii=False)
        assert admin_key not in dump
        assert viewer_key not in dump
        assert row["key_hash"] not in dump


def test_rbac_default_off_and_role_enforcement(tmp_path: Path) -> None:
    # Default local path (RBAC disabled): existing admin local behavior works.
    with TestClient(create_app(_settings(tmp_path / "default"))) as client:
        response = client.post(
            "/api/v1/generation/tasks", json={"raw_prompt": PROMPT}
        )
        assert response.status_code == 200
        assert response.json()["status"] == "succeeded"

    with TestClient(
        create_app(_settings(tmp_path / "rbac", rbac_enabled=True))
    ) as client:
        # No role header => least privilege viewer, write denied + audited.
        denied = client.post(
            "/api/v1/generation/tasks", json={"raw_prompt": PROMPT}
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "forbidden"
        audit = client.app.state.container.db.fetchall(
            "SELECT action, detail_json FROM audit_log WHERE action = 'rbac.denied'"
        )
        assert audit
        assert "role_missing_permission" in audit[0]["detail_json"]

        editor = client.post(
            "/api/v1/generation/tasks",
            headers={"X-Role": "editor"},
            json={"raw_prompt": PROMPT},
        )
        assert editor.status_code == 200
        assert editor.json()["status"] == "succeeded"
        assert client.get(
            "/api/v1/api-keys", headers={"X-Role": "editor"}
        ).status_code == 403
        assert client.get(
            "/api/v1/api-keys", headers={"X-Role": "admin"}
        ).status_code == 200
        assert client.get(
            "/api/v1/tenants/tenant_demo/usage", headers={"X-Role": "viewer"}
        ).status_code == 200
        assert client.post(
            "/api/v1/quality/reviews",
            headers={"X-Role": "viewer"},
            json={"kind": "quality_evaluation", "item_id": "x", "decision": "pass"},
        ).status_code == 403


def test_rate_limit_returns_429_retry_after_and_audit(tmp_path: Path) -> None:
    with TestClient(
        create_app(
            _settings(
                tmp_path,
                rate_limit_enabled=True,
                rate_limit_rpm=2,
            )
        )
    ) as client:
        codes = [
            client.get("/api/v1/eval/shadow").status_code for _ in range(3)
        ]
        assert codes == [200, 200, 429]
        limited = client.get("/api/v1/eval/shadow")
        assert limited.status_code == 429
        assert int(limited.headers["Retry-After"]) >= 1
        assert limited.json()["error"]["code"] == "rate_limited"
        db = client.app.state.container.db
        assert db.fetchall(
            "SELECT action FROM audit_log WHERE action = 'rate_limit.exceeded'"
        )
        health = client.get("/health").json()
        assert health["backends"]["rate_limit"]["effective"] == "memory"
        assert health["backends"]["rate_limit"]["degraded"] is False


def test_usage_billing_cost_attribution_aggregation(tmp_path: Path) -> None:
    price_path = tmp_path / "prices.json"
    price_path.write_text(
        json.dumps(
            {
                "currency": "USD",
                "models": {
                    "mock/seedance-mock-v1": {
                        "per_1k_tokens": 0.01,
                        "per_call": 0.005,
                        "per_second": 0.0001,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    with TestClient(
        create_app(
            _settings(
                tmp_path,
                billing_enabled=True,
                billing_currency="USD",
                billing_price_table_path=str(price_path),
            )
        )
    ) as client:
        generated = client.post(
            "/api/v1/generation/tasks", headers=HA, json={"raw_prompt": PROMPT}
        ).json()
        assert generated["status"] == "succeeded"
        task_id = generated["task_id"]
        db = client.app.state.container.db
        usage_row = db.fetchone(
            "SELECT * FROM model_usage WHERE tenant_id = ? ORDER BY created_at DESC LIMIT 1",
            ("tenant_a",),
        )
        assert usage_row["task_id"] == task_id
        assert usage_row["harness_version"] == "v1"
        assert usage_row["provider"] == "mock"
        assert usage_row["model"] == "seedance-mock-v1"
        assert usage_row["currency"] == "USD"
        assert int(usage_row["token_count"]) > 0
        assert int(usage_row["duration_ms"]) == 5000

        usage = client.get(
            "/api/v1/tenants/tenant_a/usage", headers=HA
        ).json()
        assert usage["usage"]["calls"] == 1
        assert usage["usage"]["tokens"] == int(usage_row["token_count"])
        assert usage["usage"]["duration_ms"] == 5000
        assert usage["windows"]["day"]["calls"] == 1
        assert usage["windows"]["month"]["calls"] == 1
        assert usage["windows"]["all"]["calls"] == 1
        assert usage["remaining"]["all"]["calls"] == 10000 - 1
        assert usage["storage"]["objects_count"] >= 1

        billing = client.get(
            "/api/v1/tenants/tenant_a/billing/summary",
            headers=HA,
            params={"window": "month"},
        ).json()
        assert billing["billing_enabled"] is True
        assert billing["currency"] == "USD"
        assert billing["summary"]["calls"] == 1
        assert billing["summary"]["priced_cost_placeholder"] > 0
        assert billing["by_provider_model"][0]["model"] == "seedance-mock-v1"
        assert billing["by_provider_model"][0]["priced_cost_placeholder"] > 0
        assert billing["price_table"]["degraded"] is False
        assert billing["price_table"]["source"] == "file"

        by_model = client.get(
            "/api/v1/billing/costs",
            headers=HA,
            params={"group_by": "model", "window": "month"},
        ).json()
        assert by_model["count"] == 1
        model_item = by_model["items"][0]
        assert model_item["provider"] == "mock"
        assert model_item["model"] == "seedance-mock-v1"
        assert model_item["task_count"] == 1
        assert "v1" in model_item["harness_versions"]
        assert model_item["priced_cost_placeholder"] > 0
        assert by_model["totals"]["calls"] == 1

        for group_by in ("tenant", "project", "day"):
            report = client.get(
                "/api/v1/billing/costs",
                headers=HA,
                params={"group_by": group_by},
            )
            assert report.status_code == 200, report.text
            body = report.json()
            assert body["count"] == 1
            assert body["items"][0]["calls"] == 1

        empty = client.get(
            "/api/v1/tenants/tenant_b/billing/summary", headers=HB
        ).json()
        assert empty["summary"]["calls"] == 0
        assert empty["by_provider_model"] == []
        assert client.get(
            "/api/v1/billing/costs", headers=HB, params={"group_by": "model"}
        ).json()["items"] == []
        assert client.get(
            "/api/v1/billing/costs",
            headers=HA,
            params={"group_by": "invalid"},
        ).status_code == 422

    # Missing price table is explicit degraded, never blocks startup.
    with TestClient(
        create_app(
            _settings(
                tmp_path / "missing_price",
                billing_enabled=True,
                billing_price_table_path=str(tmp_path / "no-such.json"),
            )
        )
    ) as client:
        health = client.get("/health").json()
        assert health["backends"]["billing"]["degraded"] is True
        assert "price_table_fallback" in health["backends"]["billing"]["reason"]
