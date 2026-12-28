from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "model-registry-admin.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        model_registry_refresh_seconds=0.0,
    )
    values.update(overrides)
    return Settings(**values)


def _public_models(client: TestClient) -> list[dict]:
    response = client.get("/api/v1/models/registry")
    assert response.status_code == 200, response.text
    return response.json()["models"]


def _admin_detail(client: TestClient, route_key: str) -> dict:
    response = client.get(f"/api/v1/admin/model-registry/{route_key}")
    assert response.status_code == 200, response.text
    return response.json()


def _new_model_payload(client: TestClient, suffix: str, *, provider: str = "tencent") -> dict:
    payload = copy.deepcopy(_admin_detail(client, "tencent:hy4-flash")["model"])
    payload["provider"] = provider
    payload["model_name"] = f"heart-admin-{suffix}"
    payload["route_key"] = f"{provider}:heart-admin-{suffix}"
    payload["display_name"] = f"Heart Admin {suffix}"
    payload["vendor"] = "heart-admin"
    payload["priority"] = 5
    for definition in payload["capability_definitions"]:
        definition["code"] = f"{definition['code']}_{suffix}"
        for binding in definition["bindings"]:
            binding["upstreamModel"] = payload["model_name"]
    return payload


def _config_hashes() -> dict[str, str]:
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted((ROOT / "configs" / "models").glob("registry*.json"))
    }


def test_admin_model_registry_requires_authentication_and_admin(tmp_path: Path) -> None:
    app = create_app(
        _settings(
            tmp_path,
            auth_enabled=True,
            service_token="unit-service-token",
        )
    )
    with TestClient(app) as client:
        missing = client.get("/api/v1/admin/model-registry")
        assert missing.status_code == 401
        assert missing.json()["error"]["code"] == "auth_required"
        denied = client.get(
            "/api/v1/admin/model-registry",
            headers={"Authorization": "Bearer unit-service-token"},
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "admin_required"
        allowed = client.get(
            "/api/v1/models/registry",
            headers={"Authorization": "Bearer unit-service-token"},
        )
        assert allowed.status_code == 200


def test_admin_model_registry_crud_hot_effect_and_audit(client) -> None:
    before_hashes = _config_hashes()
    before_count = len(_public_models(client))
    payload = _new_model_payload(client, "crud")

    created = client.post("/api/v1/admin/model-registry/models", json=payload)
    assert created.status_code == 201, created.text
    created_body = created.json()
    assert created_body["route_key"] == payload["route_key"]
    assert created_body["revision"] == 1
    assert created_body["source"] == "database"
    assert created_body["overridden"] is True
    assert created_body["model"]["model_name"] == payload["model_name"]

    public = _public_models(client)
    assert len(public) == before_count + 1
    created_public = next(
        item for item in public if item["route_key"] == payload["route_key"]
    )
    assert created_public["model_name"] == payload["model_name"]
    assert created_public["capability_definitions"][0]["bindings"][0]["protocol"] == "openai-compatible-text"

    detail = _admin_detail(client, payload["route_key"])
    assert detail["revision"] == 1
    assert detail["model"]["upstream"]["base_url"]

    updated_payload = copy.deepcopy(payload)
    updated_payload["display_name"] = "Heart Admin CRUD updated"
    updated_payload["priority"] = 9
    updated = client.put(
        f"/api/v1/admin/model-registry/models/{payload['route_key']}",
        json={"expected_revision": 1, "model": updated_payload},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["revision"] == 2
    assert updated.json()["model"]["priority"] == 9

    stale = client.put(
        f"/api/v1/admin/model-registry/models/{payload['route_key']}",
        json={"expected_revision": 1, "model": updated_payload},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "conflict"
    assert stale.json()["error"]["details"]["current_revision"] == 2

    disabled = client.post(
        f"/api/v1/admin/model-registry/models/{payload['route_key']}/status",
        json={"status": "disabled", "expected_revision": 2},
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["revision"] == 3
    assert disabled.json()["model"]["status"] == "disabled"
    assert disabled.json()["enabled"] is False
    disabled_public = next(
        item
        for item in _public_models(client)
        if item["route_key"] == payload["route_key"]
    )
    assert disabled_public["status"] == "disabled"

    enabled = client.post(
        f"/api/v1/admin/model-registry/models/{payload['route_key']}/status",
        json={"status": "active", "expected_revision": 3},
    )
    assert enabled.status_code == 200
    assert enabled.json()["revision"] == 4
    assert enabled.json()["enabled"] is True

    audit_rows = client.app.state.container.db.fetchall(
        "SELECT action, resource_id, detail_json FROM audit_log "
        "WHERE resource_type = 'model_registry' ORDER BY created_at ASC"
    )
    actions = [row["action"] for row in audit_rows]
    assert "admin.model_registry.created" in actions
    assert "admin.model_registry.updated" in actions
    assert "admin.model_registry.status_changed" in actions
    details = [json.loads(row["detail_json"]) for row in audit_rows]
    assert any(item.get("route_key") == payload["route_key"] for item in details)
    assert _config_hashes() == before_hashes


def test_admin_model_registry_file_baseline_override_merge(client) -> None:
    route_key = "tencent:hy4-flash"
    before = {item["route_key"]: item for item in _public_models(client)}
    base_detail = _admin_detail(client, route_key)
    assert base_detail["revision"] == 0
    assert base_detail["source"] == "config"
    payload = copy.deepcopy(base_detail["model"])
    payload["display_name"] = "File baseline edited"

    edited = client.put(
        f"/api/v1/admin/model-registry/models/{route_key}",
        json={"expected_revision": 0, "model": payload},
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["revision"] == 1
    assert edited.json()["source"] == "database"
    assert edited.json()["model"]["display_name"] == "File baseline edited"

    after = {item["route_key"]: item for item in _public_models(client)}
    assert before.keys() == after.keys()
    assert after[route_key]["display_name"] == "File baseline edited"
    for key, item in before.items():
        if key == route_key:
            continue
        assert after[key] == item
    base_entry = client.app.state.container.model_registry.base_entry(route_key)
    assert base_entry is not None
    assert base_entry.display_name != "File baseline edited"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: payload.update(vendor=""),
        lambda payload: payload.update(capability_definitions=[]),
        lambda payload: payload["capability_definitions"][0].update(generateMode="unknown_mode"),
        lambda payload: payload["capability_definitions"][0]["bindings"][0].update(protocol="grpc-unknown"),
        lambda payload: payload.update(harness_product="missing.product"),
        lambda payload: payload["capability_definitions"][0]["parameters"][0].update(type="unsupported"),
        lambda payload: payload["capability_definitions"][0]["bindings"][0].update(defaultBinding=False),
    ],
)
def test_admin_model_registry_invalid_data_returns_422(client, mutate) -> None:
    payload = _new_model_payload(client, "invalid")
    mutate(payload)
    response = client.post("/api/v1/admin/model-registry/validate", json=payload)
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["error"]["code"] == "validation_error"
    assert body["error"]["details"]["valid"] is False
    assert body["error"]["details"]["errors"]
    assert body["error"]["details"]["errors"][0]["path"]
    assert client.app.state.container.db.fetchone(
        "SELECT COUNT(*) AS count FROM model_registry_override"
    )["count"] == 0


def test_admin_model_registry_rejects_duplicate_route_key(client) -> None:
    payload = copy.deepcopy(_admin_detail(client, "tencent:hy4-flash")["model"])
    response = client.post("/api/v1/admin/model-registry/validate", json=payload)
    assert response.status_code == 422
    errors = response.json()["error"]["details"]["errors"]
    assert any(item["code"] == "route_key_exists" for item in errors)
    created = client.post("/api/v1/admin/model-registry/models", json=payload)
    assert created.status_code == 409
    assert created.json()["error"]["code"] == "conflict"


def test_admin_model_registry_validate_is_dry_run(client) -> None:
    payload = _new_model_payload(client, "dryrun")
    response = client.post("/api/v1/admin/model-registry/validate", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["valid"] is True
    assert body["mode"] == "create"
    assert body["normalized"]["route_key"] == payload["route_key"]
    assert client.app.state.container.db.fetchone(
        "SELECT COUNT(*) AS count FROM model_registry_override"
    )["count"] == 0
    assert len(_public_models(client)) == 175

    created = client.post("/api/v1/admin/model-registry/models", json=payload)
    assert created.status_code == 201
    update_validation = client.post(
        "/api/v1/admin/model-registry/validate",
        params={"mode": "update"},
        json=payload,
    )
    assert update_validation.status_code == 200
    assert update_validation.json()["valid"] is True
    create_again = client.post("/api/v1/admin/model-registry/validate", json=payload)
    assert create_again.status_code == 422


def test_admin_model_registry_restart_and_multiworker_refresh(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app_a = create_app(settings)
    app_b = create_app(_settings(tmp_path))
    with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
        payload = _new_model_payload(client_a, "multiworker")
        created = client_a.post("/api/v1/admin/model-registry/models", json=payload)
        assert created.status_code == 201, created.text
        observed = client_b.get(
            "/api/v1/models/registry", params={"route_key": payload["route_key"]}
        )
        assert observed.status_code == 200
        assert observed.json()["count"] == 1
    restarted = create_app(_settings(tmp_path))
    with TestClient(restarted) as client_c:
        persisted = client_c.get(
            "/api/v1/models/registry", params={"route_key": payload["route_key"]}
        )
        assert persisted.status_code == 200
        assert persisted.json()["count"] == 1
        listed = client_c.get(
            "/api/v1/admin/model-registry", params={"keyword": payload["route_key"]}
        )
        assert listed.status_code == 200
        assert listed.json()["total"] == 1


def test_admin_model_registry_reload_and_schema(client) -> None:
    payload = _new_model_payload(client, "reload")
    assert client.post("/api/v1/admin/model-registry/models", json=payload).status_code == 201
    reloaded = client.post("/api/v1/admin/model-registry/reload")
    assert reloaded.status_code == 200, reloaded.text
    body = reloaded.json()
    assert body["reloaded"] is True
    assert body["base_count"] == 175
    assert body["override_count"] == 1
    assert body["effective_count"] == 176
    assert body["source"] == "config+database"
    columns = {
        row["name"]: row for row in client.app.state.container.db.fetchall(
            "PRAGMA table_info(model_registry_override)"
        )
    }
    assert {
        "route_key", "payload_json", "revision", "status", "enabled",
        "source", "created_by", "updated_by", "created_at", "updated_at",
    } <= set(columns)


def test_admin_model_registry_openapi_contract(client) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    expected = {
        "/api/v1/admin/model-registry",
        "/api/v1/admin/model-registry/{route_key}",
        "/api/v1/admin/model-registry/validate",
        "/api/v1/admin/model-registry/models",
        "/api/v1/admin/model-registry/models/{route_key}",
        "/api/v1/admin/model-registry/models/{route_key}/status",
        "/api/v1/admin/model-registry/reload",
    }
    assert expected <= set(paths)
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    entry_schema = schemas.get("ModelEntry-Input") or schemas["ModelEntry"]
    entry_fields = set(entry_schema["properties"])
    assert {
        "provider", "model_name", "route_key", "vendor", "modality", "task",
        "harness_product", "capability_definitions", "status",
    } <= entry_fields
    update_fields = set(schemas["ModelRegistryUpdateRequest"]["properties"])
    assert {"expected_revision", "model"} <= update_fields
    status_fields = set(schemas["ModelRegistryStatusRequest"]["properties"])
    assert {"status", "expected_revision"} <= status_fields
    list_fields = set(schemas["ModelRegistryListResponse"]["properties"])
    assert {"items", "count", "total", "page", "page_size", "pages"} <= list_fields


def test_existing_175_model_snapshot_is_unchanged_by_create(client) -> None:
    before = _public_models(client)
    assert len(before) == 175
    payload = _new_model_payload(client, "snapshot")
    created = client.post("/api/v1/admin/model-registry/models", json=payload)
    assert created.status_code == 201
    after = _public_models(client)
    assert len(after) == 176
    after_by_key = {item["route_key"]: item for item in after}
    for item in before:
        assert after_by_key[item["route_key"]] == item


def test_admin_model_registry_unknown_route_is_404(client) -> None:
    assert client.get("/api/v1/admin/model-registry/nope:missing").status_code == 404
    payload = _new_model_payload(client, "missing")
    missing = client.put(
        "/api/v1/admin/model-registry/models/nope:missing",
        json={"expected_revision": 0, "model": payload},
    )
    assert missing.status_code == 404
