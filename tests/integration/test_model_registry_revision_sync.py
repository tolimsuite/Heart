from __future__ import annotations

import copy
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app
from app.domain.models.model_registry import ModelEntry

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = "/api/v1/models/registry"


def _settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "model-registry-revision.sqlite",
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
    payload["model_name"] = f"revision-{suffix}"
    payload["route_key"] = f"tencent:revision-{suffix}"
    payload["display_name"] = f"Revision {suffix}"
    payload["vendor"] = "heart-admin"
    payload["priority"] = 5
    for definition in payload["capability_definitions"]:
        definition["code"] = f"{definition['code']}_{suffix}"
        for binding in definition["bindings"]:
            binding["upstreamModel"] = payload["model_name"]
    return payload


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


def _revision_rows(app) -> list[dict]:
    return app.state.container.model_registry.db.fetchall(
        "SELECT revision, route_key, change_type, previous_revision, actor, source, detail_json "
        "FROM model_registry_change ORDER BY revision"
    )


def test_admin_crud_appends_monotonic_revisions_and_integer_since(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        base = client.get(REGISTRY).json()
        assert base["registry_revision"] == 0
        payload = _new_payload(client, "crud")
        route_key = payload["route_key"]

        created = client.post("/api/v1/admin/model-registry/models", json=payload)
        assert created.status_code == 201, created.text
        after_create = client.get(REGISTRY).json()
        assert after_create["registry_revision"] == 1
        delta_create = client.get(REGISTRY, params={"since": 0}).json()
        assert delta_create == {
            "registry_version": after_create["registry_version"],
            "registry_revision": 1,
            "since": 0,
            "changes": [
                {"revision": 1, "route_key": route_key, "change_type": "created"}
            ],
            "removed": [],
        }

        updated_payload = copy.deepcopy(payload)
        updated_payload["display_name"] = "Revision Updated"
        updated_payload["priority"] = 9
        updated = client.put(
            f"/api/v1/admin/model-registry/models/{route_key}",
            json={"expected_revision": 1, "model": updated_payload},
        )
        assert updated.status_code == 200, updated.text
        assert client.get(REGISTRY).json()["registry_revision"] == 2
        delta_update = client.get(REGISTRY, params={"since": 1}).json()
        assert delta_update["changes"] == [
            {"revision": 2, "route_key": route_key, "change_type": "updated"}
        ]
        assert delta_update["removed"] == []

        disabled = client.post(
            f"/api/v1/admin/model-registry/models/{route_key}/status",
            json={"status": "disabled", "expected_revision": 2},
        )
        assert disabled.status_code == 200, disabled.text
        assert client.get(REGISTRY).json()["registry_revision"] == 3
        delta_status = client.get(REGISTRY, params={"since": 2}).json()
        assert delta_status["changes"] == [
            {"revision": 3, "route_key": route_key, "change_type": "status_changed"}
        ]

        deleted = client.delete(
            f"/api/v1/admin/model-registry/models/{route_key}", params={"expected_revision": 3}
        )
        assert deleted.status_code == 200, deleted.text
        after_delete = client.get(REGISTRY).json()
        assert after_delete["registry_revision"] == 4
        assert after_delete["count"] == base["count"]
        delta_delete = client.get(REGISTRY, params={"since": 3}).json()
        assert delta_delete["changes"] == [
            {"revision": 4, "route_key": route_key, "change_type": "deleted"}
        ]
        assert delta_delete["removed"] == [route_key]
        assert client.get(REGISTRY, params={"since": 4}).json()["changes"] == []
        assert client.get(REGISTRY, params={"since": 4}).json()["removed"] == []

        rows = _revision_rows(app)
        assert [row["change_type"] for row in rows] == [
            "created",
            "updated",
            "status_changed",
            "deleted",
        ]
        assert [row["previous_revision"] for row in rows] == [0, 1, 2, 3]
        assert all(row["source"] == "admin" for row in rows)
        assert all(row["actor"] == "user_demo" for row in rows)
        assert all(json.loads(row["detail_json"])["digest"] for row in rows)


def test_reload_records_marker_and_config_baseline_diff(tmp_path: Path) -> None:
    registry_file = tmp_path / "registry-revision.json"
    registry_file.write_text(
        json.dumps(
            {
                "version": "v1",
                "models": [_base_model("tencent:alpha", 10), _base_model("tencent:beta", 11)],
            }
        ),
        encoding="utf-8",
    )
    app = create_app(_settings(tmp_path, model_registry_path=str(registry_file)))
    with TestClient(app) as client:
        assert client.get(REGISTRY).json()["registry_revision"] == 0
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
        full = client.get(REGISTRY).json()
        assert full["registry_revision"] == 4
        delta = client.get(REGISTRY, params={"since": 0}).json()
        assert [item["revision"] for item in delta["changes"]] == [1, 2, 3, 4]
        assert delta["changes"][0]["change_type"] == "reloaded"
        assert delta["changes"][0]["route_key"] == "*"
        assert {(item["route_key"], item["change_type"]) for item in delta["changes"][1:]} == {
            ("tencent:gamma", "created"),
            ("tencent:alpha", "updated"),
            ("tencent:beta", "deleted"),
        }
        assert delta["removed"] == ["tencent:beta"]
        rows = _revision_rows(app)
        assert all(row["source"] == "admin" for row in rows)
        assert all(row["change_type"] != "reloaded" for row in rows[1:])
        alpha_row = next(row for row in rows if row["route_key"] == "tencent:alpha")
        detail = json.loads(alpha_row["detail_json"])
        assert detail["previous_digest"] != detail["digest"]
        assert detail["registry_version"] == full["registry_version"]
        assert detail["origin"] == "reload"

        etag = client.get(REGISTRY).headers["etag"]
        before = len(_revision_rows(app))
        assert client.post("/api/v1/admin/model-registry/reload").status_code == 200
        assert len(_revision_rows(app)) == before
        assert client.get(REGISTRY).headers["etag"] == etag
        assert client.get(REGISTRY).json()["registry_revision"] == 4


def test_automatic_refresh_records_config_source(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        store = app.state.container.model_registry
        entry = ModelEntry.model_validate(_base_model("tencent:auto-refresh", 10))
        store.insert_override(entry, actor="external-admin")
        full = client.get(REGISTRY).json()
        assert full["registry_revision"] == 2
        rows = _revision_rows(app)
        assert [row["change_type"] for row in rows] == ["reloaded", "created"]
        assert [row["source"] for row in rows] == ["config", "config"]
        assert [row["actor"] for row in rows] == ["system", "system"]
        assert client.get(REGISTRY, params={"since": 0}).json()["removed"] == []


def test_integer_since_validation_and_legacy_string_branch(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        full = client.get(REGISTRY)
        body = full.json()
        assert isinstance(body["registry_revision"], int)
        assert body["registry_revision"] == 0
        assert body["version"] == body["registry_version"]
        for required in (
            "updated_at",
            "source",
            "degraded",
            "degradation_reason",
            "routing_enabled",
            "strategy",
            "count",
            "models",
            "items",
        ):
            assert required in body

        for value in ("-1", "-2", "1.5", "1e3", "+1"):
            response = client.get(REGISTRY, params={"since": value})
            assert response.status_code == 422, (value, response.text)
            assert response.json()["error"]["code"] == "validation_error"
            assert response.json()["error"]["details"]["parameter"] == "since"
            assert response.json()["error"]["details"]["reason"] == "invalid_decimal_revision"

        future = body["registry_revision"] + 1
        response = client.get(REGISTRY, params={"since": future})
        assert response.status_code == 422
        assert response.json()["error"]["details"]["reason"] == "future_revision"

        duplicate = client.get(REGISTRY, params=[("since", "0"), ("since", "1")])
        assert duplicate.status_code == 422
        assert duplicate.json()["error"]["details"]["reason"] == "duplicate_parameter"

        legacy_unknown = client.get(REGISTRY, params={"since": "v1-any"})
        assert legacy_unknown.status_code == 410
        assert legacy_unknown.json()["error"]["code"] == "since_unknown"

        legacy_current = client.get(REGISTRY, params={"since": body["registry_version"]})
        assert legacy_current.status_code == 200
        legacy_body = legacy_current.json()
        assert legacy_body["mode"] == "incremental"
        assert legacy_body["up_to_date"] is True
        assert legacy_body["changes"] == {"upsert": [], "removed": []}

        assert client.get(REGISTRY, params={"since": 0}).json()["changes"] == []
        assert client.get(
            REGISTRY, params={"since": 0, "provider": "tencent"}
        ).status_code == 422

        etag = full.headers["etag"]
        assert client.get(REGISTRY, headers={"If-None-Match": etag}).status_code == 304
        current_delta = client.get(REGISTRY, params={"since": 0})
        delta_etag = current_delta.headers["etag"]
        assert client.get(
            REGISTRY, params={"since": 0}, headers={"If-None-Match": delta_etag}
        ).status_code == 304


def test_concurrent_revision_appends_are_unique_and_monotonic(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        store = app.state.container.model_registry

        def record(index: int) -> int:
            return store.record_admin_change(
                f"tencent:concurrent-{index}", "created", actor="tester"
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            revisions = list(pool.map(record, range(16)))
        assert len(set(revisions)) == 16
        assert sorted(revisions) == list(range(1, 17))
        assert client.get(REGISTRY).json()["registry_revision"] == 16
        rows = _revision_rows(app)
        assert len({row["revision"] for row in rows}) == 16
