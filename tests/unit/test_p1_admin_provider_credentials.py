from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides):
    data = tmp_path / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "provider-credentials.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        model_routing_enabled=True,
    )
    values.update(overrides)
    return Settings(**values)


def test_provider_credential_reference_rotates_without_restart(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("TENCENT_API_KEY", raising=False)
    monkeypatch.setenv("HEART_TEST_PROVIDER_KEY_A", "alpha-provider-value")
    monkeypatch.setenv("HEART_TEST_PROVIDER_KEY_B", "beta-provider-value")
    app = create_app(_settings(tmp_path))
    container = app.state.container
    adapter = container.provider_registry.find("tencent")
    entry = container.model_registry.by_route_key("tencent:hy-image-v3.5")[0]
    assert adapter is not None and entry.upstream is not None
    assert adapter.configured is False
    assert adapter.health == "unconfigured"
    assert adapter._api_key(entry) is None

    with TestClient(app) as client:
        first = client.put(
            "/api/v1/admin/provider-credentials/TENCENT_API_KEY",
            json={
                "provider": "tencent",
                "secret_reference": "env:HEART_TEST_PROVIDER_KEY_A",
            },
        )
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["env_name"] == "TENCENT_API_KEY"
        assert body["source"] == "env"
        assert body["version"] == 1
        assert body["rotated"] is False
        assert "secret_reference" not in body
        assert "alpha-provider-value" not in json.dumps(body)
        assert "HEART_TEST_PROVIDER_KEY_A" not in json.dumps(body)
        # No restart: the same adapter/routers immediately observe the credential.
        assert adapter.configured is True
        assert adapter.health == "healthy"
        assert adapter._api_key(entry) == "alpha-provider-value"
        assert container.upstream_relay._api_key(entry.upstream) == "alpha-provider-value"

        rotated = client.put(
            "/api/v1/admin/provider-credentials/TENCENT_API_KEY",
            json={
                "provider": "tencent",
                "secret_reference": "env:HEART_TEST_PROVIDER_KEY_B",
            },
        )
        assert rotated.status_code == 200, rotated.text
        rotated_body = rotated.json()
        assert rotated_body["version"] == 2
        assert rotated_body["rotated"] is True
        assert rotated_body["rotated_at"]
        assert "beta-provider-value" not in json.dumps(rotated_body)
        assert adapter._api_key(entry) == "beta-provider-value"
        assert container.upstream_relay._api_key(entry.upstream) == "beta-provider-value"

        listing = client.get("/api/v1/admin/provider-credentials")
        assert listing.status_code == 200, listing.text
        payload = listing.json()
        assert payload["count"] == 1
        assert payload["items"][0]["version"] == 2
        serialized = json.dumps(payload)
        assert "secret_reference" not in serialized
        assert "HEART_TEST_PROVIDER_KEY_B" not in serialized
        assert "beta-provider-value" not in serialized

        stored = container.db.fetchone(
            "SELECT secret_reference, version FROM provider_credential WHERE env_name = ?",
            ("TENCENT_API_KEY",),
        )
        assert stored["secret_reference"] == "env:HEART_TEST_PROVIDER_KEY_B"
        assert stored["version"] == 2
        audit_rows = container.db.fetchall(
            "SELECT detail_json FROM audit_log WHERE action = 'admin.provider_credential.updated'"
        )
        assert len(audit_rows) == 2
        audit_text = json.dumps([dict(row) for row in audit_rows])
        assert "alpha-provider-value" not in audit_text
        assert "beta-provider-value" not in audit_text
        assert "HEART_TEST_PROVIDER_KEY" not in audit_text

        removed = client.delete("/api/v1/admin/provider-credentials/TENCENT_API_KEY")
        assert removed.status_code == 200, removed.text
        assert removed.json()["removed"] is True
        assert adapter.configured is False
        assert adapter._api_key(entry) is None


def test_provider_credential_rejects_raw_or_unresolvable_values(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("TENCENT_API_KEY", raising=False)
    app = create_app(_settings(tmp_path))
    container = app.state.container
    with TestClient(app) as client:
        raw = client.put(
            "/api/v1/admin/provider-credentials/TENCENT_API_KEY",
            json={"provider": "tencent", "secret_reference": "sk-this-is-a-raw-secret"},
        )
        assert raw.status_code == 422, raw.text
        assert raw.json()["error"]["code"] == "validation_error"
        assert "sk-this-is-a-raw-secret" not in raw.text

        missing = client.put(
            "/api/v1/admin/provider-credentials/TENCENT_API_KEY",
            json={"provider": "tencent", "secret_reference": "env:HEART_TEST_MISSING_KEY"},
        )
        assert missing.status_code == 422, missing.text
        assert missing.json()["error"]["code"] == "credential_unresolvable"

        vault_local = client.put(
            "/api/v1/admin/provider-credentials/TENCENT_API_KEY",
            json={"provider": "tencent", "secret_reference": "vault:secret/data/heart#api_key"},
        )
        assert vault_local.status_code == 422, vault_local.text
        assert vault_local.json()["error"]["code"] == "credential_reference_unavailable"

        not_found = client.delete(
            "/api/v1/admin/provider-credentials/TENCENT_API_KEY"
        )
        assert not_found.status_code == 404
        count = container.db.fetchone(
            "SELECT COUNT(*) AS n FROM provider_credential"
        )
        assert count["n"] == 0
