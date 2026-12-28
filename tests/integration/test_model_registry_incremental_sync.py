from __future__ import annotations

import copy
import json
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
        db_path=data / "model-registry-since.sqlite",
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
    payload["model_name"] = f"since-{suffix}"
    payload["route_key"] = f"tencent:since-{suffix}"
    payload["display_name"] = f"Since {suffix}"
    payload["vendor"] = "heart-admin"
    payload["priority"] = 5
    for definition in payload["capability_definitions"]:
        definition["code"] = f"{definition['code']}_{suffix}"
        for binding in definition["bindings"]:
            binding["upstreamModel"] = payload["model_name"]
    return payload


def _full_models(full_body: dict) -> dict[str, dict]:
    return {item["route_key"]: item for item in full_body["models"]}


def _apply_delta(mirror: dict[str, dict], delta: dict) -> dict[str, dict]:
    updated = dict(mirror)
    for item in delta["changes"]["upsert"]:
        updated[item["route_key"]] = item
    for key in delta["changes"]["removed"]:
        updated.pop(key, None)
    return updated


def _base_model(route: str, priority: int) -> dict:
    return {
        "provider": "tencent",
        "model_name": route.split(":", 1)[1],
        "route_key": route,
        "priority": priority,
        "status": "active",
        "vendor": "qwen",
        "modality": "video",
    }


def test_since_current_version_returns_up_to_date_metadata_only(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        full = client.get(REGISTRY)
        assert full.status_code == 200
        base = full.json()
        version = base["registry_version"]
        delta_response = client.get(REGISTRY, params={"since": version})
        assert delta_response.status_code == 200
        delta = delta_response.json()
        assert delta["mode"] == "incremental"
        assert delta["since"] == version
        assert delta["version"] == version == delta["registry_version"]
        assert delta["up_to_date"] is True
        assert delta["change_count"] == 0
        assert delta["changes"] == {"upsert": [], "removed": []}
        assert "models" not in delta and "items" not in delta and "count" not in delta
        for key in (
            "updated_at",
            "source",
            "degraded",
            "degradation_reason",
            "routing_enabled",
            "strategy",
        ):
            assert delta[key] == base[key]
        etag = delta_response.headers.get("etag")
        assert etag is not None
        assert delta_response.headers.get("cache-control") == "no-cache"
        cached = client.get(
            REGISTRY, params={"since": version}, headers={"If-None-Match": etag}
        )
        assert cached.status_code == 304
        assert cached.content == b""
        assert cached.headers.get("etag") == etag


def test_since_returns_net_upsert_then_tombstone_and_matches_full_catalog(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        base_full = client.get(REGISTRY).json()
        base_version = base_full["registry_version"]
        base_mirror = _full_models(base_full)
        payload = _new_payload(client, "crud")
        route_key = payload["route_key"]

        created = client.post("/api/v1/admin/model-registry/models", json=payload)
        assert created.status_code == 201, created.text
        rev1_full = client.get(REGISTRY).json()
        rev1_version = rev1_full["registry_version"]
        assert rev1_full["count"] == base_full["count"] + 1
        assert rev1_version != base_version
        delta1_response = client.get(REGISTRY, params={"since": base_version})
        assert delta1_response.status_code == 200
        delta1 = delta1_response.json()
        assert delta1["version"] == rev1_version
        assert delta1["up_to_date"] is False
        assert delta1["change_count"] == 1
        assert delta1["changes"]["removed"] == []
        assert [item["route_key"] for item in delta1["changes"]["upsert"]] == [route_key]
        upserted = delta1["changes"]["upsert"][0]
        assert "upstream" not in upserted
        assert "relay_ready" in upserted
        assert upserted == _full_models(rev1_full)[route_key]
        assert _apply_delta(base_mirror, delta1) == _full_models(rev1_full)

        # Reloading without changes must be idempotent: no extra log rows, same delta.
        store = app.state.container.model_registry
        rows_before = len(store.db.fetchall("SELECT seq FROM model_registry_change_log"))
        assert client.post("/api/v1/admin/model-registry/reload").status_code == 200
        repeat = client.get(REGISTRY, params={"since": base_version}).json()
        assert repeat == delta1
        rows_after = len(store.db.fetchall("SELECT seq FROM model_registry_change_log"))
        assert rows_after == rows_before

        updated_payload = copy.deepcopy(payload)
        updated_payload["display_name"] = "Since Updated"
        updated_payload["priority"] = 7
        updated = client.put(
            f"/api/v1/admin/model-registry/models/{route_key}",
            json={"expected_revision": 1, "model": updated_payload},
        )
        assert updated.status_code == 200, updated.text
        rev2_full = client.get(REGISTRY).json()
        rev2_version = rev2_full["registry_version"]
        delta2 = client.get(REGISTRY, params={"since": base_version}).json()
        assert delta2["version"] == rev2_version
        assert delta2["change_count"] == 1
        assert delta2["changes"]["removed"] == []
        assert delta2["changes"]["upsert"] == [_full_models(rev2_full)[route_key]]
        assert delta2["changes"]["upsert"][0]["display_name"] == "Since Updated"
        assert _apply_delta(base_mirror, delta2) == _full_models(rev2_full)
        delta2_from_rev1 = client.get(REGISTRY, params={"since": rev1_version}).json()
        assert delta2_from_rev1["changes"]["upsert"] == delta2["changes"]["upsert"]

        disabled = client.post(
            f"/api/v1/admin/model-registry/models/{route_key}/status",
            json={"status": "disabled", "expected_revision": 2},
        )
        assert disabled.status_code == 200, disabled.text
        rev3_full = client.get(REGISTRY).json()
        rev3_version = rev3_full["registry_version"]
        delta3 = client.get(REGISTRY, params={"since": rev2_version}).json()
        assert delta3["changes"]["removed"] == []
        assert delta3["changes"]["upsert"] == [_full_models(rev3_full)[route_key]]
        assert delta3["changes"]["upsert"][0]["status"] == "disabled"
        assert _apply_delta(_full_models(rev2_full), delta3) == _full_models(rev3_full)

        deleted = client.delete(
            f"/api/v1/admin/model-registry/models/{route_key}", params={"expected_revision": 3}
        )
        assert deleted.status_code == 200, deleted.text
        final_full = client.get(REGISTRY).json()
        assert final_full["count"] == base_full["count"]
        assert final_full["registry_version"] == base_version
        delta_delete = client.get(REGISTRY, params={"since": rev3_version}).json()
        assert delta_delete["version"] == base_version
        assert delta_delete["up_to_date"] is False
        assert delta_delete["change_count"] == 1
        assert delta_delete["changes"]["upsert"] == []
        assert delta_delete["changes"]["removed"] == [route_key]
        assert _apply_delta(_full_models(rev3_full), delta_delete) == _full_models(final_full)
        # Coalesced from an older state that still contained the route: final state wins.
        delta_from_rev2 = client.get(REGISTRY, params={"since": rev2_version}).json()
        assert delta_from_rev2["changes"]["upsert"] == []
        assert delta_from_rev2["changes"]["removed"] == [route_key]
        # Version returned to the content-addressed base: up-to-date again.
        at_base = client.get(REGISTRY, params={"since": base_version}).json()
        assert at_base["up_to_date"] is True
        assert at_base["changes"] == {"upsert": [], "removed": []}


def test_since_delete_override_on_baseline_reverts_as_upsert(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        base_full = client.get(REGISTRY).json()
        base_version = base_full["registry_version"]
        route_key = "tencent:hy4-flash"
        detail = client.get(f"/api/v1/admin/model-registry/{route_key}")
        assert detail.status_code == 200
        payload = copy.deepcopy(detail.json()["model"])
        payload["display_name"] = "Baseline Overridden"
        payload["priority"] = 501
        overridden = client.put(
            f"/api/v1/admin/model-registry/models/{route_key}",
            json={"expected_revision": 0, "model": payload},
        )
        assert overridden.status_code == 200, overridden.text
        overridden_full = client.get(REGISTRY).json()
        overridden_version = overridden_full["registry_version"]
        assert overridden_version != base_version
        delta_create = client.get(REGISTRY, params={"since": base_version}).json()
        assert delta_create["changes"]["removed"] == []
        assert [m["route_key"] for m in delta_create["changes"]["upsert"]] == [route_key]
        assert delta_create["changes"]["upsert"][0]["display_name"] == "Baseline Overridden"
        assert _apply_delta(_full_models(base_full), delta_create) == _full_models(overridden_full)

        deleted = client.delete(
            f"/api/v1/admin/model-registry/models/{route_key}", params={"expected_revision": 1}
        )
        assert deleted.status_code == 200, deleted.text
        reverted_full = client.get(REGISTRY).json()
        assert reverted_full["registry_version"] == base_version
        delta_revert = client.get(REGISTRY, params={"since": overridden_version}).json()
        assert delta_revert["changes"]["removed"] == []
        assert [m["route_key"] for m in delta_revert["changes"]["upsert"]] == [route_key]
        assert delta_revert["changes"]["upsert"][0]["display_name"] != "Baseline Overridden"
        assert _apply_delta(_full_models(overridden_full), delta_revert) == _full_models(reverted_full)
        assert client.get(REGISTRY, params={"since": base_version}).json()["up_to_date"] is True


def test_since_log_and_tombstone_survive_restart(tmp_path: Path) -> None:
    route_key = "tencent:since-restart"
    with TestClient(create_app(_settings(tmp_path))) as client:
        base_full = client.get(REGISTRY).json()
        base_version = base_full["registry_version"]
        base_count = base_full["count"]
        payload = _new_payload(client, "restart")
        assert payload["route_key"] == route_key
        assert client.post("/api/v1/admin/model-registry/models", json=payload).status_code == 201
        rev1_full = client.get(REGISTRY).json()
        rev1_version = rev1_full["registry_version"]
        assert rev1_full["count"] == base_count + 1

    # Fresh application/process over the same database: the change log is durable.
    with TestClient(create_app(_settings(tmp_path))) as client:
        recovered_full = client.get(REGISTRY).json()
        assert recovered_full["registry_version"] == rev1_version
        assert recovered_full["count"] == base_count + 1
        delta = client.get(REGISTRY, params={"since": base_version})
        assert delta.status_code == 200, delta.text
        body = delta.json()
        assert body["version"] == rev1_version
        assert [m["route_key"] for m in body["changes"]["upsert"]] == [route_key]
        assert body["changes"]["removed"] == []
        assert _apply_delta(_full_models(base_full), body) == _full_models(recovered_full)
        deleted = client.delete(
            f"/api/v1/admin/model-registry/models/{route_key}", params={"expected_revision": 1}
        )
        assert deleted.status_code == 200, deleted.text

    # Tombstone is durable too: a client still at rev1 gets removed after another restart.
    with TestClient(create_app(_settings(tmp_path))) as client:
        final_full = client.get(REGISTRY).json()
        assert final_full["registry_version"] == base_version
        assert final_full["count"] == base_count
        delta = client.get(REGISTRY, params={"since": rev1_version})
        assert delta.status_code == 200, delta.text
        body = delta.json()
        assert body["version"] == base_version
        assert body["up_to_date"] is False
        assert body["changes"]["upsert"] == []
        assert body["changes"]["removed"] == [route_key]
        assert _apply_delta(_full_models(rev1_full), body) == _full_models(final_full)
        assert client.get(REGISTRY, params={"since": base_version}).json()["up_to_date"] is True


def test_since_tracks_baseline_file_changes_and_removals(tmp_path: Path) -> None:
    registry_file = tmp_path / "registry-test.json"
    registry_file.write_text(
        json.dumps(
            {
                "version": "v1",
                "models": [_base_model("tencent:alpha", 10), _base_model("tencent:beta", 11)],
            }
        ),
        encoding="utf-8",
    )
    settings = _settings(tmp_path, model_registry_path=str(registry_file))
    with TestClient(create_app(settings)) as client:
        base_full = client.get(REGISTRY).json()
        assert base_full["count"] == 2
        base_version = base_full["registry_version"]
        registry_file.write_text(
            json.dumps(
                {
                    "version": "v1",
                    "models": [_base_model("tencent:alpha", 20), _base_model("tencent:gamma", 12)],
                }
            ),
            encoding="utf-8",
        )
        reloaded = client.post("/api/v1/admin/model-registry/reload")
        assert reloaded.status_code == 200, reloaded.text
        changed_full = client.get(REGISTRY).json()
        changed_version = changed_full["registry_version"]
        assert changed_version != base_version
        delta = client.get(REGISTRY, params={"since": base_version}).json()
        assert delta["version"] == changed_version
        assert {m["route_key"] for m in delta["changes"]["upsert"]} == {
            "tencent:alpha",
            "tencent:gamma",
        }
        assert delta["changes"]["removed"] == ["tencent:beta"]
        assert delta["change_count"] == 3
        assert _apply_delta(_full_models(base_full), delta) == _full_models(changed_full)

        # A baseline version bump with identical route content still advances the version anchor.
        registry_file.write_text(
            json.dumps(
                {
                    "version": "v2",
                    "models": [_base_model("tencent:alpha", 20), _base_model("tencent:gamma", 12)],
                }
            ),
            encoding="utf-8",
        )
        assert client.post("/api/v1/admin/model-registry/reload").status_code == 200
        bumped_full = client.get(REGISTRY).json()
        bumped_version = bumped_full["registry_version"]
        assert bumped_version != changed_version
        only_version = client.get(REGISTRY, params={"since": changed_version}).json()
        assert only_version["version"] == bumped_version
        assert only_version["up_to_date"] is False
        assert only_version["changes"] == {"upsert": [], "removed": []}
        assert only_version["change_count"] == 0
        assert client.get(REGISTRY, params={"since": bumped_version}).json()["up_to_date"] is True


def test_since_unknown_and_blank_versions_return_410(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        current_version = client.get(REGISTRY).json()["registry_version"]
        for value in ("v1-any", "", "   ", "v9-deadbeef", current_version + "-extra"):
            response = client.get(REGISTRY, params={"since": value})
            assert response.status_code == 410, (value, response.text)
            body = response.json()
            assert body["error"]["code"] == "since_unknown"
            assert body["error"]["details"]["parameter"] == "since"
            assert body["error"]["details"]["since"] == value
            assert body["error"]["details"]["current_version"] == current_version
            assert body["error"]["details"]["action"] == "fetch_full_registry"
            assert "changes" not in body and "models" not in body


def test_since_rejects_combination_with_filters(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        base_version = client.get(REGISTRY).json()["registry_version"]
        cases = [
            ({"since": base_version, "provider": "tencent"}, ["provider"]),
            ({"since": base_version, "status": "active"}, ["status"]),
            ({"since": base_version, "route_key": "tencent:hy4-flash"}, ["route_key"]),
            (
                {
                    "since": base_version,
                    "provider": "tencent",
                    "status": "active",
                    "route_key": "tencent:hy4-flash",
                },
                ["provider", "status", "route_key"],
            ),
        ]
        for params, conflicts in cases:
            response = client.get(REGISTRY, params=params)
            assert response.status_code == 422, (params, response.text)
            body = response.json()
            assert body["error"]["code"] == "since_filter_unsupported"
            assert body["error"]["details"]["parameter"] == "since"
            assert body["error"]["details"]["conflicts"] == conflicts
            assert "changes" not in body
        blank_filter = client.get(REGISTRY, params={"since": base_version, "provider": "   "})
        assert blank_filter.status_code == 200, blank_filter.text
        assert blank_filter.json()["up_to_date"] is True
        # Filtered full reads without since keep working.
        filtered = client.get(REGISTRY, params={"provider": "tencent"})
        assert filtered.status_code == 200
        assert filtered.json()["count"] > 0
        assert all(item["provider"] == "tencent" for item in filtered.json()["models"])


def test_since_etag_is_specific_to_incremental_response(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        full_response = client.get(REGISTRY)
        base_version = full_response.json()["registry_version"]
        full_etag = full_response.headers["etag"]
        up_response = client.get(REGISTRY, params={"since": base_version})
        up_etag = up_response.headers["etag"]
        payload = _new_payload(client, "etag")
        assert client.post("/api/v1/admin/model-registry/models", json=payload).status_code == 201
        delta_response = client.get(REGISTRY, params={"since": base_version})
        delta_etag = delta_response.headers["etag"]
        assert len({full_etag, up_etag, delta_etag}) == 3
        assert delta_response.json()["changes"]["upsert"][0]["route_key"] == payload["route_key"]
        cached = client.get(
            REGISTRY, params={"since": base_version}, headers={"If-None-Match": delta_etag}
        )
        assert cached.status_code == 304 and cached.content == b""
        assert cached.headers.get("etag") == delta_etag
        stale = client.get(
            REGISTRY, params={"since": base_version}, headers={"If-None-Match": up_etag}
        )
        assert stale.status_code == 200
        assert stale.json()["changes"]["upsert"][0]["route_key"] == payload["route_key"]


def test_since_permissions_do_not_regress(tmp_path: Path) -> None:
    service_token = "registry-since-service-token"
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
        assert client.get(REGISTRY, params={"since": "v1-any"}).status_code == 401
        headers = {"Authorization": f"Bearer {service_token}"}
        full = client.get(REGISTRY, headers=headers)
        assert full.status_code == 200
        version = full.json()["registry_version"]
        delta = client.get(REGISTRY, params={"since": version}, headers=headers)
        assert delta.status_code == 200
        assert delta.json()["up_to_date"] is True
        assert client.get("/api/v1/admin/model-registry", headers=headers).status_code == 403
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
        admin_delta = client.get(REGISTRY, params={"since": version})
        assert admin_delta.status_code == 200
        assert admin_delta.json()["mode"] == "incremental"
