from __future__ import annotations

import copy
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = "/api/v1/models/registry"


def _settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "model-registry-version-etag.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        model_registry_refresh_seconds=0.0,
    )
    values.update(overrides)
    return Settings(**values)


def _new_payload(client: TestClient, suffix: str) -> dict:
    detail = client.get("/api/v1/admin/model-registry/tencent:hy4-flash")
    assert detail.status_code == 200, detail.text
    payload = copy.deepcopy(detail.json()["model"])
    payload["model_name"] = f"version-etag-{suffix}"
    payload["route_key"] = f"tencent:version-etag-{suffix}"
    payload["display_name"] = f"Version ETag {suffix}"
    payload["vendor"] = "heart-admin"
    payload["priority"] = 5
    for definition in payload["capability_definitions"]:
        definition["code"] = f"{definition['code']}_{suffix}"
        for binding in definition["bindings"]:
            binding["upstreamModel"] = payload["model_name"]
    return payload


def test_registry_version_and_etag_track_admin_changes(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        first = client.get(REGISTRY)
        assert first.status_code == 200
        etag = first.headers.get("etag")
        assert etag is not None
        assert etag.startswith('"') and etag.endswith('"')
        assert first.headers.get("cache-control") == "no-cache"
        first_body = first.json()
        assert first_body["registry_version"] == first_body["version"]
        assert first_body["updated_at"]
        base_version = first_body["version"]
        base_count = first_body["count"]

        repeat = client.get(REGISTRY)
        assert repeat.json() == first_body
        assert repeat.headers["etag"] == etag

        cached = client.get(REGISTRY, headers={"If-None-Match": etag})
        assert cached.status_code == 304
        assert cached.content == b""
        assert cached.headers.get("etag") == etag
        assert client.get(REGISTRY, headers={"If-None-Match": f"W/{etag}"}).status_code == 304
        assert client.get(
            REGISTRY, headers={"If-None-Match": f'"other", {etag}'}
        ).status_code == 304
        assert client.get(REGISTRY, headers={"If-None-Match": "*"}).status_code == 304
        assert client.get(REGISTRY, headers={"If-None-Match": '"stale"'}).status_code == 200

        payload = _new_payload(client, "crud")
        created = client.post("/api/v1/admin/model-registry/models", json=payload)
        assert created.status_code == 201, created.text
        after_create = client.get(REGISTRY)
        assert after_create.status_code == 200
        create_body = after_create.json()
        assert create_body["count"] == base_count + 1
        assert create_body["version"] != base_version
        assert create_body["registry_version"] == create_body["version"]
        assert create_body["updated_at"] != first_body["updated_at"]
        create_etag = after_create.headers["etag"]
        assert create_etag != etag
        assert client.get(REGISTRY, headers={"If-None-Match": etag}).status_code == 200
        assert client.get(
            REGISTRY, headers={"If-None-Match": create_etag}
        ).status_code == 304

        reloaded = client.post("/api/v1/admin/model-registry/reload")
        assert reloaded.status_code == 200, reloaded.text
        assert reloaded.json()["registry_version"] == create_body["version"]
        stable = client.get(REGISTRY)
        assert stable.json()["version"] == create_body["version"]
        assert stable.json()["updated_at"] == create_body["updated_at"]
        assert stable.headers["etag"] == create_etag

        updated_payload = copy.deepcopy(payload)
        updated_payload["display_name"] = "Version ETag updated"
        updated_payload["priority"] = 9
        updated = client.put(
            f"/api/v1/admin/model-registry/models/{payload['route_key']}",
            json={"expected_revision": 1, "model": updated_payload},
        )
        assert updated.status_code == 200, updated.text
        after_update = client.get(REGISTRY)
        update_body = after_update.json()
        assert update_body["version"] != create_body["version"]
        update_etag = after_update.headers["etag"]
        assert update_etag != create_etag
        assert client.get(REGISTRY, headers={"If-None-Match": create_etag}).status_code == 200

        disabled = client.post(
            f"/api/v1/admin/model-registry/models/{payload['route_key']}/status",
            json={"status": "disabled", "expected_revision": 2},
        )
        assert disabled.status_code == 200, disabled.text
        after_status = client.get(REGISTRY)
        status_body = after_status.json()
        assert status_body["version"] != update_body["version"]
        assert status_body["version"] != create_body["version"]
        assert after_status.headers["etag"] != update_etag

        deleted = client.delete(
            f"/api/v1/admin/model-registry/models/{payload['route_key']}",
            params={"expected_revision": 3},
        )
        assert deleted.status_code == 200, deleted.text
        after_delete = client.get(REGISTRY).json()
        assert after_delete["count"] == base_count
        assert after_delete["version"] != status_body["version"]
        assert after_delete["version"] == base_version
        assert after_delete["updated_at"] == first_body["updated_at"]


def test_registry_etag_is_specific_to_filtered_payload(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        full = client.get(REGISTRY)
        assert full.status_code == 200
        full_etag = full.headers["etag"]
        filtered = client.get(REGISTRY, params={"route_key": "tencent:hy4-flash"})
        assert filtered.status_code == 200
        assert filtered.json()["count"] == 1
        assert filtered.json()["count"] < full.json()["count"]
        assert filtered.headers["etag"] != full_etag
        assert client.get(
            REGISTRY,
            params={"route_key": "tencent:hy4-flash"},
            headers={"If-None-Match": full_etag},
        ).status_code == 200
        assert client.get(
            REGISTRY,
            params={"route_key": "tencent:hy4-flash"},
            headers={"If-None-Match": filtered.headers["etag"]},
        ).status_code == 304


# v2 asserted 501 since_not_supported; superseded by v3 incremental sync (contract §17).
# The explicit-signal behaviour is retained for unknown versions, now 410 since_unknown.
def test_registry_since_is_explicitly_unknown_for_unknown_version(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        response = client.get(REGISTRY, params={"since": "v1-any"})
        assert response.status_code == 410
        body = response.json()
        assert body["error"]["code"] == "since_unknown"
        assert body["error"]["details"]["parameter"] == "since"
        assert body["error"]["details"]["since"] == "v1-any"
        assert body["error"]["details"]["action"] == "fetch_full_registry"
        assert body["error"]["details"]["current_version"] == client.get(REGISTRY).json()["registry_version"]
        assert "models" not in body
        assert "changes" not in body


def test_registry_etag_permissions_do_not_regress(tmp_path: Path) -> None:
    service_token = "registry-etag-service-token"
    app = create_app(
        _settings(
            tmp_path,
            auth_enabled=True,
            service_token=service_token,
            admin_session_secret="admin-session-secret",
            service_token_allowed_tenants="right-hand",
            default_tenant_id="right-hand",
        )
    )
    with TestClient(app) as client:
        assert client.get(REGISTRY).status_code == 401
        headers = {"Authorization": f"Bearer {service_token}"}
        allowed = client.get(REGISTRY, headers=headers)
        assert allowed.status_code == 200
        etag = allowed.headers["etag"]
        assert allowed.json()["registry_version"] == allowed.json()["version"]
        conditional = client.get(REGISTRY, headers={**headers, "If-None-Match": etag})
        assert conditional.status_code == 304
        assert client.get("/api/v1/admin/model-registry", headers=headers).status_code == 403
        assert client.get("/api/v1/admin/model-registry").status_code == 401
        assert client.get("/api/v1/admin/integration/righthand", headers=headers).status_code == 403

        session = app.state.container.brainid_oidc._issue_session(
            {
                "sub": "brainid-admin-1",
                "username": "admin",
                "name": "Admin",
                "email": "admin@example.test",
                "usertype": "admin",
            }
        )
        client.cookies.set("heart_admin_session", session)
        assert client.get("/api/v1/admin/model-registry").status_code == 200
        assert client.get(REGISTRY).status_code == 200
