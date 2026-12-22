from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.contracts import VideoCreateRequest
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]
TENANT = "tenant_demo"


def _settings(base: Path, **overrides) -> Settings:
    data = base / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "authz.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        auth_enabled=True,
        brainid_oidc_issuer="https://brainid.example/oidc",
        brainid_oidc_client_id="heart-user",
        brainid_oidc_client_secret="unit-oidc-secret",
        admin_session_secret="unit-session-secret",
        brainid_oidc_allow_non_admin_sessions=True,
    )
    values.update(overrides)
    return Settings(**values)


def _token(container, user_id: str) -> str:
    return container.brainid_oidc._issue_session(
        {
            "sub": user_id,
            "username": user_id,
            "name": user_id.title(),
            "email": f"{user_id}@example.test",
            "usertype": "user",
        }
    )


def test_ordinary_user_cannot_access_or_modify_another_users_resources(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        container = app.state.container
        db = container.db
        alice_task = container.task_repository.create(
            tenant_id=TENANT, user_id="alice", task_type="generation", status="success",
            input_data={"trace_id": "trace_alice"},
        )
        bob_task = container.task_repository.create(
            tenant_id=TENANT, user_id="bob", task_type="generation", status="success",
            input_data={"trace_id": "trace_bob"},
        )
        alice_memory = container.memory_service.write(
            content="Alice project visual constraint: red coat in rainy Shanghai.",
            tenant_id=TENANT, user_id="alice", project_id="p1", source_type="manual_note",
        ).memory
        bob_memory = container.memory_service.write(
            content="Bob project visual constraint: blue coat in sunny Beijing.",
            tenant_id=TENANT, user_id="bob", project_id="p1", source_type="manual_note",
        ).memory
        alice_video = container.video_service.create_video(
            VideoCreateRequest(tenant_id=TENANT, user_id="alice", uri="mock://authz/alice.mp4", filename="alice.mp4")
        )
        bob_video = container.video_service.create_video(
            VideoCreateRequest(tenant_id=TENANT, user_id="bob", uri="mock://authz/bob.mp4", filename="bob.mp4")
        )
        alice_video_task = container.task_repository.create(
            tenant_id=TENANT, user_id="alice", task_type="video_decompose", status="success",
            video_id=alice_video["video_id"], input_data={"trace_id": "trace_video_alice"},
        )
        client.cookies.set("heart_admin_session", _token(container, "alice"))

        own_task = client.get(f"/api/v1/tasks/{alice_task['id']}")
        assert own_task.status_code == 200
        assert client.get(f"/api/v1/tasks/{bob_task['id']}").status_code == 404
        assert client.get(f"/api/v1/tasks/{bob_task['id']}/audit").status_code == 404
        assert client.post(f"/api/v1/tasks/{bob_task['id']}/cancel").status_code == 404

        own_memory = client.get(f"/api/v1/memory/{alice_memory.id}")
        assert own_memory.status_code == 200
        assert client.get(f"/api/v1/memory/{bob_memory.id}").status_code == 404
        assert client.get(f"/api/v1/memory/{bob_memory.id}/lineage").status_code == 404
        assert client.patch(f"/api/v1/memory/{bob_memory.id}", json={"content": "tamper"}).status_code == 404
        assert client.delete(f"/api/v1/memory/{bob_memory.id}").status_code == 404
        untouched = container.memory_service.get_memory(bob_memory.id, tenant_id=TENANT)
        assert untouched is not None and untouched.status == "active"

        own_video = client.get(f"/api/v1/videos/{alice_video['video_id']}/segments")
        assert own_video.status_code == 200
        assert client.get(f"/api/v1/videos/{bob_video['video_id']}/segments").status_code == 404
        assert client.get(
            f"/api/v1/tasks/{alice_video_task['id']}/version-tree"
        ).status_code == 200

        client.cookies.set("heart_admin_session", _token(container, "bob"))
        assert client.get(f"/api/v1/tasks/{bob_task['id']}").status_code == 200
        assert client.get(f"/api/v1/tasks/{alice_task['id']}").status_code == 404
        assert client.get(f"/api/v1/tasks/{alice_video_task['id']}/version-tree").status_code == 404
        # A video owned by another user returns no task nodes rather than leaking its tree.
        other_tree = client.get(f"/api/v1/videos/{alice_video['video_id']}/version-tree")
        assert other_tree.status_code == 200
        assert other_tree.json()["nodes"] == []
        denied_events = db.fetchall(
            "SELECT action FROM audit_log WHERE action = 'auth.service_tenant_forbidden'"
        )
        assert denied_events == []


def test_service_token_can_be_scoped_to_explicit_tenant_allowlist(tmp_path: Path) -> None:
    app = create_app(
        _settings(
            tmp_path,
            service_token="unit-service-token",
            service_token_allowed_tenants="tenant_a, tenant_b",
        )
    )
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer unit-service-token"}
        allowed = client.get(
            "/api/v1/models/registry", headers={**headers, "X-Tenant-Id": "tenant_a"}
        )
        assert allowed.status_code == 200
        denied = client.get(
            "/api/v1/models/registry", headers={**headers, "X-Tenant-Id": "tenant_c"}
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "service_tenant_forbidden"
        audits = app.state.container.db.fetchall(
            "SELECT tenant_id, status FROM audit_log WHERE action = 'auth.service_tenant_forbidden'"
        )
        assert audits == [{"tenant_id": "tenant_c", "status": "denied"}]
        default_denied = client.get("/api/v1/models/registry", headers=headers)
        assert default_denied.status_code == 403
        assert default_denied.json()["error"]["code"] == "service_tenant_forbidden"
