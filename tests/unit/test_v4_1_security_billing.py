from __future__ import annotations

from pathlib import Path

import pytest

from app.capabilities.governance.security.api_keys import ApiKeyService, KmsAdapter
from app.capabilities.governance.security.rate_limit import RateLimiter
from app.capabilities.governance.security.rbac import (
    ROLES,
    required_permission,
    role_has_permission,
)
from app.core.config.settings import Settings
from app.infrastructure.persistence.database import Database


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def test_v41_settings_defaults_and_env(monkeypatch, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    assert settings.auth_enabled is False
    assert settings.rbac_enabled is False
    assert settings.api_key_auth_enabled is False
    assert settings.rate_limit_enabled is False
    assert settings.rate_limit_rpm == 600
    assert settings.billing_enabled is False
    assert settings.billing_currency == "USD"
    assert settings.billing_price_table_path is None
    assert settings.tenant_enforcement_enabled is True
    assert settings.kms_backend == "local"
    assert settings.kms_vault_url is None
    assert settings.kms_vault_token is None

    monkeypatch.setenv("MEMORY_GATEWAY_AUTH_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_RBAC_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_API_KEY_AUTH_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_RATE_LIMIT_RPM", "7")
    monkeypatch.setenv("MEMORY_GATEWAY_BILLING_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_BILLING_CURRENCY", "CNY")
    monkeypatch.setenv("MEMORY_GATEWAY_BILLING_PRICE_TABLE_PATH", "C:/tmp/prices.json")
    monkeypatch.setenv("MEMORY_GATEWAY_TENANT_ENFORCEMENT_ENABLED", "false")
    monkeypatch.setenv("MEMORY_GATEWAY_KMS_BACKEND", "env")
    monkeypatch.setenv("KMS_VAULT_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("KMS_VAULT_TOKEN", "unit-vault-token")
    from app.core.config.settings import get_settings

    get_settings.cache_clear()
    try:
        parsed = get_settings()
        assert parsed.auth_enabled is True
        assert parsed.rbac_enabled is True
        assert parsed.api_key_auth_enabled is True
        assert parsed.rate_limit_enabled is True
        assert parsed.rate_limit_rpm == 7
        assert parsed.billing_enabled is True
        assert parsed.billing_currency == "CNY"
        assert parsed.billing_price_table_path == "C:/tmp/prices.json"
        assert parsed.tenant_enforcement_enabled is False
        assert parsed.kms_backend == "env"
        assert parsed.kms_vault_url == "http://127.0.0.1:9"
        assert parsed.kms_vault_token == "unit-vault-token"
    finally:
        get_settings.cache_clear()


def test_rbac_role_permission_matrix_and_route_mapping() -> None:
    assert {"owner", "admin", "editor", "viewer", "auditor"}.issubset(set(ROLES))
    assert required_permission("POST", "/api/v1/generation/tasks") == "generation:submit"
    assert required_permission("GET", "/api/v1/eval/offline-runs/x") == "eval:read"
    assert required_permission("POST", "/api/v1/calibration/apply") == "calibration:apply"
    assert required_permission("POST", "/api/v1/harness/profiles") == "harness:manage"
    assert required_permission("GET", "/api/v1/tenants/tenant_demo/usage") == "billing:read"
    assert required_permission("POST", "/api/v1/api-keys") == "apikey:manage"
    assert role_has_permission("viewer", "memory:read") is True
    assert role_has_permission("viewer", "generation:submit") is False
    assert role_has_permission("viewer", "apikey:read") is False
    assert role_has_permission("editor", "generation:submit") is True
    assert role_has_permission("editor", "harness:manage") is False
    assert role_has_permission("auditor", "quality:review") is True
    assert role_has_permission("admin", "harness:manage") is True
    assert role_has_permission("owner", "apikey:manage") is True


def test_api_key_hash_prefix_listing_revoke_and_rotation(tmp_path: Path) -> None:
    db = Database(tmp_path / "keys.sqlite")
    db.init_schema()
    settings = _settings(tmp_path)
    service = ApiKeyService(db, settings)
    created = service.create(
        tenant_id="tenant_a",
        user_id="user_a",
        role="admin",
        name="unit key",
        scopes=["generation:submit"],
    )
    raw = created["api_key"]
    assert raw.startswith("mgw_")
    assert created["key_prefix"] == raw[:14]
    row = db.fetchone("SELECT * FROM api_key WHERE id = ?", (created["id"],))
    assert row["key_hash"] != raw
    assert raw not in (row["key_hash"] or "")
    assert len(row["key_hash"]) == 64
    listed = service.list("tenant_a")
    serialized = str(listed)
    assert raw not in serialized
    assert row["key_hash"] not in serialized
    assert "api_key" not in listed["items"][0]
    assert "key_hash" not in listed["items"][0]
    assert service.list("tenant_b")["items"] == []

    auth = service.authenticate(raw)
    assert auth is not None
    assert auth["tenant_id"] == "tenant_a"
    assert auth["user_id"] == "user_a"
    assert auth["role"] == "admin"
    assert auth["scopes"] == ["generation:submit"]
    assert service.authenticate("mgw_invalid") is None

    # Another tenant cannot revoke the key.
    try:
        service.revoke(created["id"], tenant_id="tenant_b")
        raise AssertionError("tenant isolation missing")
    except Exception as exc:
        assert getattr(exc, "status_code", None) == 404
    assert service.authenticate(raw) is not None

    rotated = service.rotate(created["id"], tenant_id="tenant_a")
    assert rotated["id"] != created["id"]
    assert rotated["rotated_from"] == created["id"]
    assert rotated["api_key"] != raw
    assert service.authenticate(raw) is None
    assert service.authenticate(rotated["api_key"]) is not None
    revoked = service.revoke(rotated["id"], tenant_id="tenant_a")
    assert revoked["status"] == "revoked"
    assert service.authenticate(rotated["api_key"]) is None
    # Listing never leaks plaintext or hashes after lifecycle changes.
    assert row["key_hash"] not in str(service.list("tenant_a"))

    env_settings = _settings(tmp_path, kms_backend="env")
    import os

    os.environ.pop("MEMORY_GATEWAY_API_KEY_PEPPER", None)
    os.environ.pop("API_KEY_PEPPER", None)
    kms = KmsAdapter(env_settings)
    assert kms.degraded is True
    assert kms.degradation_reason == "missing_pepper:env"
    vault = KmsAdapter(
        _settings(tmp_path, kms_backend="vault", kms_vault_url=None, kms_vault_token=None)
    )
    assert vault.degraded is True
    assert vault.degradation_reason == "missing_credentials:vault"


class _FakeRedis:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.values: dict[str, int] = {}

    def incr(self, key):
        if self.fail:
            raise RuntimeError("redis down")
        self.values[key] = self.values.get(key, 0) + 1
        return self.values[key]

    def expire(self, key, seconds):
        return True

    def ttl(self, key):
        return 60

    def get(self, key):
        return self.values.get(key, 0)


def test_rate_limiter_memory_limit_and_redis_fallback(tmp_path: Path) -> None:
    settings = _settings(tmp_path, rate_limit_enabled=True, rate_limit_rpm=2)
    limiter = RateLimiter(settings)
    assert limiter.check("tenant:user")["allowed"] is True
    assert limiter.check("tenant:user")["allowed"] is True
    blocked = limiter.check("tenant:user")
    assert blocked["allowed"] is False
    assert blocked["retry_after"] >= 1
    assert limiter.check("tenant:other")["allowed"] is True

    fake = _FakeRedis()
    redis_limiter = RateLimiter(settings, redis_client=fake)
    assert redis_limiter.backend == "redis"
    assert redis_limiter.check("a:b")["allowed"] is True
    assert redis_limiter.check("a:b")["allowed"] is True
    assert redis_limiter.check("a:b")["allowed"] is False

    failing = RateLimiter(settings, redis_client=_FakeRedis(fail=True))
    first = failing.check("fallback:key")
    assert first["allowed"] is True
    assert first["backend"] == "memory"
    assert failing.degraded is True
    assert failing.degradation_reason and "redis_runtime_fallback" in failing.degradation_reason
