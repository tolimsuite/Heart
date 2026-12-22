from __future__ import annotations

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
        db_path=data / "admin.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def test_admin_manages_tenants_and_members_with_audit(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/admin/tenants",
            json={"tenant_id": "acme-studio", "name": "Acme Studio"},
        )
        assert created.status_code == 200, created.text
        assert created.json()["id"] == "acme-studio"
        assert created.json()["member_count"] == 0

        duplicate = client.post(
            "/api/v1/admin/tenants",
            json={"tenant_id": "acme-studio", "name": "Other"},
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "conflict"

        renamed = client.patch(
            "/api/v1/admin/tenants/acme-studio", json={"name": "Acme Production"}
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["name"] == "Acme Production"

        member = client.post(
            "/api/v1/admin/tenants/acme-studio/members",
            json={"user_id": "editor@acme", "name": "Editor", "email": "Editor@Acme.Test"},
        )
        assert member.status_code == 200, member.text
        assert member.json()["tenant_id"] == "acme-studio"
        assert member.json()["email"] == "editor@acme.test"

        duplicate_member = client.post(
            "/api/v1/admin/tenants/acme-studio/members",
            json={"user_id": "editor@acme", "name": "Again"},
        )
        assert duplicate_member.status_code == 409

        updated = client.patch(
            "/api/v1/admin/tenants/acme-studio/members/editor@acme",
            json={"name": "Senior Editor", "email": None},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["name"] == "Senior Editor"
        assert updated.json()["email"] is None

        listing = client.get(
            "/api/v1/admin/tenants", params={"limit": 10, "offset": 0}
        )
        assert listing.status_code == 200, listing.text
        payload = listing.json()
        assert payload["total"] >= 1
        acme = next(item for item in payload["items"] if item["id"] == "acme-studio")
        assert acme["name"] == "Acme Production"
        assert acme["member_count"] == 1

        members = client.get("/api/v1/admin/tenants/acme-studio/members")
        assert members.status_code == 200, members.text
        assert members.json()["total"] == 1
        assert members.json()["items"][0]["name"] == "Senior Editor"

        missing = client.get("/api/v1/admin/tenants/no-such-tenant/members")
        assert missing.status_code == 404

        db = app.state.container.db
        actions = [
            row["action"]
            for row in db.fetchall(
                "SELECT action FROM audit_log WHERE action LIKE 'admin.%' ORDER BY created_at"
            )
        ]
        assert actions == [
            "admin.tenant.created",
            "admin.tenant.updated",
            "admin.member.created",
            "admin.member.updated",
        ]
        audit = db.fetchone(
            "SELECT user_id, resource_id, detail_json FROM audit_log "
            "WHERE action = 'admin.member.updated'"
        )
        assert audit["user_id"] == "user_demo"
        assert audit["resource_id"] == "editor@acme"
        assert "changed_fields" in audit["detail_json"]


def test_admin_directory_validates_input_and_denies_service_token(tmp_path: Path) -> None:
    app = create_app(
        _settings(
            tmp_path,
            auth_enabled=True,
            service_token="unit-service-secret",
            default_tenant_id="tenant_demo",
            default_user_id="local_admin",
        )
    )
    with TestClient(app) as client:
        no_auth = client.get("/api/v1/admin/tenants")
        assert no_auth.status_code == 401

        denied = client.get(
            "/api/v1/admin/tenants",
            headers={
                "Authorization": "Bearer unit-service-secret",
                "X-Tenant-Id": "tenant_demo",
            },
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "admin_required"

        # Local admin path uses an injected admin context only when auth is disabled,
        # so validate request shape against a separate local instance.
    local_app = create_app(_settings(tmp_path / "local"))
    with TestClient(local_app) as client:
        invalid_id = client.post(
            "/api/v1/admin/tenants", json={"tenant_id": "bad id!", "name": "Bad"}
        )
        assert invalid_id.status_code == 422
        invalid_email = client.post(
            "/api/v1/admin/tenants/tenant_demo/members",
            json={"user_id": "u1", "name": "One", "email": "not-an-email"},
        )
        assert invalid_email.status_code == 422
        assert invalid_email.json()["error"]["code"] == "validation_error"
