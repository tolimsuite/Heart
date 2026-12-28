from __future__ import annotations

import copy
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "model-registry-additions.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        model_registry_refresh_seconds=0.0,
    )
    values.update(overrides)
    return Settings(**values)


def _new_payload(client: TestClient, suffix: str) -> dict:
    payload = copy.deepcopy(
        client.get("/api/v1/admin/model-registry/tencent:tripo-3d-uv").json()["model"]
    )
    payload["model_name"] = f"heart-admin-{suffix}"
    payload["route_key"] = f"tencent:heart-admin-{suffix}"
    payload["vendor"] = "heart-admin"
    for definition in payload["capability_definitions"]:
        definition["code"] = f"{definition['code']}_{suffix}"
        for binding in definition["bindings"]:
            binding["upstreamModel"] = payload["model_name"]
    return payload


def _create(client: TestClient, suffix: str) -> dict:
    payload = _new_payload(client, suffix)
    response = client.post("/api/v1/admin/model-registry/models", json=payload)
    assert response.status_code == 201, response.text
    return payload


def _public_by_key(client: TestClient) -> dict[str, dict]:
    response = client.get("/api/v1/models/registry")
    assert response.status_code == 200
    return {item["route_key"]: item for item in response.json()["models"]}


def _insert_audit(
    client: TestClient,
    *,
    audit_id: str,
    tenant_id: str,
    created_at: str,
    user_id: str,
    action: str,
    route_key: str,
    revision: int,
    resource_type: str = "model_registry",
) -> None:
    client.app.state.container.db.execute(
        """
        INSERT INTO audit_log
          (id, tenant_id, user_id, trace_id, action, resource_type,
           resource_id, status, detail_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'ok', ?, ?)
        """,
        (
            audit_id,
            tenant_id,
            user_id,
            "test-trace",
            action,
            resource_type,
            route_key,
            json.dumps({"revision": revision, "route_key": route_key}),
            created_at,
        ),
    )


def test_delete_db_override_removes_model_and_writes_audit(client) -> None:
    before_count = len(_public_by_key(client))
    payload = _create(client, "delete-removed")
    assert len(_public_by_key(client)) == before_count + 1

    missing_revision = client.delete(
        f"/api/v1/admin/model-registry/models/{payload['route_key']}"
    )
    assert missing_revision.status_code == 422
    assert missing_revision.json()["error"]["code"] == "validation_error"
    assert any(
        error["path"] == "expected_revision"
        for error in missing_revision.json()["error"]["details"]["errors"]
    )

    deleted = client.delete(
        f"/api/v1/admin/model-registry/models/{payload['route_key']}",
        params={"expected_revision": 1},
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {
        "deleted": True,
        "route_key": payload["route_key"],
        "previous_revision": 1,
        "reverted_to": "removed",
    }
    assert payload["route_key"] not in _public_by_key(client)
    assert len(_public_by_key(client)) == before_count
    assert client.get(
        f"/api/v1/admin/model-registry/{payload['route_key']}"
    ).status_code == 404

    repeated = client.delete(
        f"/api/v1/admin/model-registry/models/{payload['route_key']}",
        params={"expected_revision": 1},
    )
    assert repeated.status_code == 404
    assert repeated.json()["error"]["code"] == "not_found"

    audit = client.get(
        "/api/v1/admin/model-registry/audit",
        params={"route_key": payload["route_key"], "action": "admin.model_registry.deleted"},
    )
    assert audit.status_code == 200, audit.text
    body = audit.json()
    assert body["total"] == 1 and body["count"] == 1
    item = body["items"][0]
    assert item["action"] == "admin.model_registry.deleted"
    assert item["actor"] == "user_demo"
    assert item["route_key"] == payload["route_key"]
    assert item["revision"] == 1
    assert item["detail"]["previous_revision"] == 1
    assert item["detail"]["reverted_to"] == "removed"


def test_delete_baseline_override_reverts_to_config(client) -> None:
    route_key = "tencent:tripo-3d-uv"
    before = _public_by_key(client)[route_key]
    detail = client.get(f"/api/v1/admin/model-registry/{route_key}").json()
    assert detail["revision"] == 0 and detail["source"] == "config"
    changed = copy.deepcopy(detail["model"])
    changed["display_name"] = "Override to delete"
    updated = client.put(
        f"/api/v1/admin/model-registry/models/{route_key}",
        json={"expected_revision": 0, "model": changed},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["revision"] == 1
    assert _public_by_key(client)[route_key]["display_name"] == "Override to delete"

    deleted = client.delete(
        f"/api/v1/admin/model-registry/models/{route_key}",
        params={"expected_revision": 1},
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["reverted_to"] == "config"
    assert _public_by_key(client)[route_key] == before
    restored = client.get(f"/api/v1/admin/model-registry/{route_key}").json()
    assert restored["revision"] == 0
    assert restored["source"] == "config"
    assert restored["overridden"] is False

    baseline_again = client.delete(
        f"/api/v1/admin/model-registry/models/{route_key}",
        params={"expected_revision": 0},
    )
    assert baseline_again.status_code == 409
    assert baseline_again.json()["error"]["code"] == "baseline_not_deletable"
    audit = client.get(
        "/api/v1/admin/model-registry/audit",
        params={"route_key": route_key, "action": "admin.model_registry.deleted"},
    ).json()
    assert audit["items"][0]["detail"]["reverted_to"] == "config"


def test_delete_conflicts_404_and_revision_guard(client) -> None:
    baseline = client.delete(
        "/api/v1/admin/model-registry/models/tencent:tripo-3d-uv",
        params={"expected_revision": 0},
    )
    assert baseline.status_code == 409
    assert baseline.json()["error"]["code"] == "baseline_not_deletable"
    assert baseline.json()["error"]["details"]["source"] == "config"

    missing = client.delete(
        "/api/v1/admin/model-registry/models/nope:missing",
        params={"expected_revision": 0},
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"

    payload = _create(client, "delete-conflict")
    conflict = client.delete(
        f"/api/v1/admin/model-registry/models/{payload['route_key']}",
        params={"expected_revision": 99},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "conflict"
    details = conflict.json()["error"]["details"]
    assert details["expected_revision"] == 99
    assert details["current_revision"] == 1
    assert payload["route_key"] in _public_by_key(client)


def test_delete_and_audit_require_admin(tmp_path: Path) -> None:
    app = create_app(
        _settings(
            tmp_path,
            auth_enabled=True,
            service_token="unit-service-token",
        )
    )
    with TestClient(app) as client:
        for path, method in (
            ("/api/v1/admin/model-registry/models/tencent:tripo-3d-uv?expected_revision=0", "delete"),
            ("/api/v1/admin/model-registry/audit", "get"),
        ):
            unauthenticated = getattr(client, method)(path)
            assert unauthenticated.status_code == 401
            assert unauthenticated.json()["error"]["code"] == "auth_required"
            denied = getattr(client, method)(
                path,
                headers={"Authorization": "Bearer unit-service-token"},
            )
            assert denied.status_code == 403
            assert denied.json()["error"]["code"] == "admin_required"


def test_audit_list_filters_pagination_sorting_and_tenant_isolation(client) -> None:
    tenant = client.app.state.container.settings.default_tenant_id
    _insert_audit(
        client,
        audit_id="audit_a",
        tenant_id=tenant,
        created_at="2026-12-25T01:02:03.000+00:00",
        user_id="alice",
        action="admin.model_registry.created",
        route_key="tencent:alpha",
        revision=1,
    )
    _insert_audit(
        client,
        audit_id="audit_b",
        tenant_id=tenant,
        created_at="2026-12-25T01:02:03.000+00:00",
        user_id="bob",
        action="admin.model_registry.updated",
        route_key="tencent:alpha",
        revision=2,
    )
    _insert_audit(
        client,
        audit_id="audit_c",
        tenant_id=tenant,
        created_at="2026-12-25T01:02:04.000+00:00",
        user_id="alice",
        action="admin.model_registry.deleted",
        route_key="tencent:beta",
        revision=3,
    )
    _insert_audit(
        client,
        audit_id="audit_d",
        tenant_id=tenant,
        created_at="2026-12-24T23:00:00.000+00:00",
        user_id="carol",
        action="admin.model_registry.created",
        route_key="tencent:gamma",
        revision=1,
    )
    _insert_audit(
        client,
        audit_id="audit_other_tenant",
        tenant_id="tenant_other",
        created_at="2026-12-25T05:00:00.000+00:00",
        user_id="alice",
        action="admin.model_registry.created",
        route_key="tencent:alpha",
        revision=1,
    )
    _insert_audit(
        client,
        audit_id="audit_other_resource",
        tenant_id=tenant,
        created_at="2026-12-25T05:00:00.000+00:00",
        user_id="alice",
        action="admin.model_registry.created",
        route_key="tencent:alpha",
        revision=1,
        resource_type="other",
    )

    page = client.get("/api/v1/admin/model-registry/audit")
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["total"] == 4 and body["count"] == 4
    assert [item["id"] for item in body["items"]] == [
        "audit_c", "audit_b", "audit_a", "audit_d"
    ]
    assert all("detail" in item and isinstance(item["detail"], dict) for item in body["items"])

    by_route = client.get(
        "/api/v1/admin/model-registry/audit", params={"route_key": "tencent:alpha"}
    ).json()
    assert [item["id"] for item in by_route["items"]] == ["audit_b", "audit_a"]

    by_action = client.get(
        "/api/v1/admin/model-registry/audit",
        params={"action": "admin.model_registry.created"},
    ).json()
    assert [item["id"] for item in by_action["items"]] == ["audit_a", "audit_d"]

    by_user = client.get(
        "/api/v1/admin/model-registry/audit", params={"user_id": "alice"}
    ).json()
    assert [item["id"] for item in by_user["items"]] == ["audit_c", "audit_a"]
    by_actor = client.get(
        "/api/v1/admin/model-registry/audit", params={"actor": "alice"}
    ).json()
    assert by_actor["items"] == by_user["items"]
    conflicting_actor = client.get(
        "/api/v1/admin/model-registry/audit",
        params={"actor": "alice", "user_id": "bob"},
    ).json()
    assert conflicting_actor["total"] == 0

    by_time = client.get(
        "/api/v1/admin/model-registry/audit",
        params={"created_from": "2026-12-25T00:00:00Z", "created_to": "2026-12-25T23:59:59Z"},
    ).json()
    assert [item["id"] for item in by_time["items"]] == [
        "audit_c", "audit_b", "audit_a"
    ]

    first = client.get(
        "/api/v1/admin/model-registry/audit", params={"page": 1, "page_size": 2}
    ).json()
    second = client.get(
        "/api/v1/admin/model-registry/audit", params={"page": 2, "page_size": 2}
    ).json()
    assert [item["id"] for item in first["items"]] == ["audit_c", "audit_b"]
    assert [item["id"] for item in second["items"]] == ["audit_a", "audit_d"]
    assert first["total"] == 4 and first["page"] == 1 and first["page_size"] == 2
    assert second["count"] == 2
    assert "audit_other_tenant" not in {item["id"] for item in body["items"]}
    assert "audit_other_resource" not in {item["id"] for item in body["items"]}

    bad_time = client.get(
        "/api/v1/admin/model-registry/audit",
        params={"created_from": "not-a-time"},
    )
    assert bad_time.status_code == 422
    assert bad_time.json()["error"]["code"] == "validation_error"
    assert bad_time.json()["error"]["details"]["errors"][0]["path"] == "created_from"


def test_admin_additions_openapi(client) -> None:
    schema = client.get("/openapi.json").json()
    paths = schema["paths"]
    assert "delete" in paths["/api/v1/admin/model-registry/models/{route_key}"]
    assert "get" in paths["/api/v1/admin/model-registry/audit"]
    delete_params = paths["/api/v1/admin/model-registry/models/{route_key}"]["delete"]["parameters"]
    expected_revision = next(
        item for item in delete_params if item["name"] == "expected_revision"
    )
    assert expected_revision["required"] is True
    audit_params = {
        item["name"]
        for item in paths["/api/v1/admin/model-registry/audit"]["get"]["parameters"]
    }
    assert {
        "route_key", "action", "actor", "user_id", "created_from", "created_to",
        "page", "page_size",
    } <= audit_params
    assert "ModelRegistryDeleteResponse" in schema["components"]["schemas"]
    assert "ModelRegistryAuditListResponse" in schema["components"]["schemas"]
