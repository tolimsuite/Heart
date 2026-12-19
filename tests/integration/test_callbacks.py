from __future__ import annotations

import hashlib
import hmac
from pathlib import Path

from app.core.config.settings import Settings
from app.core.main import create_app
from fastapi.testclient import TestClient


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_callback_is_idempotent(client):
    payload = {
        "event_id": "event_contract_1",
        "task_id": "task_contract_1",
        "status": "succeeded",
    }
    first = client.post("/api/v1/provider-callbacks/seedance", json=payload)
    second = client.post("/api/v1/provider-callbacks/seedance", json=payload)
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()["duplicate"] is False
    assert second.json()["duplicate"] is True
    assert first.json()["event_id"] == second.json()["event_id"]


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
