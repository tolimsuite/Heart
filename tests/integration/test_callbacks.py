from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

from app.core.config.settings import Settings
from app.core.main import create_app
from fastapi.testclient import TestClient


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _signed_headers(payload: dict, secret: str) -> dict:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    signature = hmac.new(secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    return {"X-Provider-Signature": signature}


def test_callback_is_idempotent(tmp_path):
    secret = "unit-callback-idempotent-secret"
    settings = Settings(
        base_dir=tmp_path,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=PROJECT_ROOT / "configs" / "harness",
        callback_signing_secret=secret,
    )
    client = TestClient(create_app(settings))
    payload = {
        "event_id": "event_contract_1",
        "task_id": "task_contract_1",
        "status": "succeeded",
    }
    headers = _signed_headers(payload, secret)
    first = client.post("/api/v1/provider-callbacks/seedance", headers=headers, json=payload)
    second = client.post("/api/v1/provider-callbacks/seedance", headers=headers, json=payload)
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()["duplicate"] is False
    assert second.json()["duplicate"] is True
    assert first.json()["event_id"] == second.json()["event_id"]
    client.close()


def test_callback_rejected_when_signing_secret_not_configured(client):
    response = client.post(
        "/api/v1/provider-callbacks/seedance",
        json={"event_id": "event_without_secret", "task_id": "task_1", "status": "succeeded"},
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "callback_signing_not_configured"


def test_signed_callback_updates_polling_generation_task(tmp_path):
    secret = "unit-callback-apply-secret"
    settings = Settings(
        base_dir=tmp_path,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=PROJECT_ROOT / "configs" / "harness",
        callback_signing_secret=secret,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        container = app.state.container
        task = container.task_repository.create(
            tenant_id="tenant_callback",
            user_id="user_callback",
            task_type="generation",
            status="polling",
            input_data={"trace_id": "trace_callback_apply"},
        )
        payload = {
            "event_id": "event_apply_1",
            "task_id": task["id"],
            "tenant_id": "tenant_ignored_for_task_scope",
            "status": "succeeded",
            "result": {"content": "provider result"},
        }
        response = client.post(
            "/api/v1/provider-callbacks/tokenhub",
            headers=_signed_headers(payload, secret),
            json=payload,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["signature_verified"] is True
        assert body["task_applied"] is True
        assert body["task_status"] == "success"
        persisted = container.task_repository.get(task["id"])
        assert persisted is not None
        assert persisted["status"] == "success"
        assert persisted["finished_at"]
        assert persisted["error"] is None
        assert persisted["output_json"]["callback"]["result"]["content"] == "provider result"
        events = container.db.fetchall(
            "SELECT tenant_id FROM event_store WHERE event_type = 'provider.callback.received'"
        )
        assert events and events[-1]["tenant_id"] == "tenant_callback"


def test_callback_signature_placeholder(tmp_path):
    settings = Settings(
        base_dir=tmp_path,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=PROJECT_ROOT / "configs" / "harness",
        callback_signing_secret=("unit-" + "secret"),
    )
    app = create_app(settings)
    client = TestClient(app)
    payload = {
        "event_id": "event_signed_1",
        "task_id": "task_signed_1",
        "status": "succeeded",
    }
    canonical = (
        '{"event_id":"event_signed_1","status":"succeeded","task_id":"task_signed_1"}'
    )
    signature = hmac.new(
        b"unit-secret",
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    response = client.post(
        "/api/v1/provider-callbacks/seedance",
        json=payload,
        headers={"X-Provider-Signature": signature},
    )
    assert response.status_code == 200, response.text
    assert response.json()["signature_verified"] is True
    client.close()


def test_callback_rejects_missing_signature_when_secret_configured(tmp_path):
    settings = Settings(
        base_dir=tmp_path,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=PROJECT_ROOT / "configs" / "harness",
        callback_signing_secret=("unit-" + "secret"),
    )
    client = TestClient(create_app(settings))
    response = client.post(
        "/api/v1/provider-callbacks/seedance",
        json={"event_id": "event_unsigned_1", "status": "succeeded"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "callback_signature_invalid"
    client.close()
