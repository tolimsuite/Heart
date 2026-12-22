"""Static, secret-free production configuration preflight."""

from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass
from typing import Any


_PRODUCTION_PROFILES = {"production", "prod"}
_NON_PRODUCTION_DB_PREFIXES = ("postgresql://", "postgres://")
_READINESS_BLOCKING_WARNINGS = {
    "mock_provider",
    "mock_media",
    "rule_quality",
    "synchronous_task_engine",
    "local_object_store",
    "policy_engine_disabled",
    "redis_url_missing",
}


def is_production_profile(profile: str | None) -> bool:
    return str(profile or "").strip().casefold() in _PRODUCTION_PROFILES


@dataclass(frozen=True)
class PreflightFinding:
    code: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


@dataclass(frozen=True)
class ProductionPreflightReport:
    profile: str
    errors: tuple[PreflightFinding, ...]
    warnings: tuple[PreflightFinding, ...]

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "profile": self.profile,
            "errors": [finding.as_dict() for finding in self.errors],
            "warnings": [finding.as_dict() for finding in self.warnings],
        }


def evaluate_production_readiness(settings: Any) -> ProductionPreflightReport:
    baseline = evaluate_production_preflight(settings)
    errors = list(baseline.errors)
    warnings: list[PreflightFinding] = []
    for finding in baseline.warnings:
        if finding.code in _READINESS_BLOCKING_WARNINGS:
            errors.append(
                PreflightFinding(
                    f"readiness_{finding.code}",
                    finding.message,
                )
            )
        else:
            warnings.append(finding)
    errors.sort(key=lambda finding: finding.code)
    warnings.sort(key=lambda finding: finding.code)
    return ProductionPreflightReport(
        profile=baseline.profile,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


def evaluate_production_preflight(settings: Any) -> ProductionPreflightReport:
    """Check the documented production security/release baseline without side effects."""

    errors: list[PreflightFinding] = []
    warnings: list[PreflightFinding] = []
    profile = str(getattr(settings, "profile", "") or "")

    def error(code: str, message: str) -> None:
        errors.append(PreflightFinding(code, message))

    def warn(code: str, message: str) -> None:
        warnings.append(PreflightFinding(code, message))

    if not is_production_profile(profile):
        error("profile_not_production", "MEMORY_GATEWAY_PROFILE must be production or prod")

    db_url = str(getattr(settings, "db_url", "") or "").strip()
    if not db_url.startswith(_NON_PRODUCTION_DB_PREFIXES):
        error("database_not_postgresql", "MEMORY_GATEWAY_DB_URL must be a PostgreSQL URL")

    vector_backend = str(getattr(settings, "vector_backend", "") or "").strip().casefold()
    if vector_backend not in {"pgvector", "qdrant"}:
        error("vector_backend_not_production", "MEMORY_GATEWAY_VECTOR_BACKEND must be pgvector or qdrant")
    elif vector_backend == "qdrant" and not str(getattr(settings, "qdrant_url", "") or "").strip():
        error("qdrant_url_missing", "QDRANT_URL is required when vector_backend is qdrant")

    for attr, code in (
        ("auth_enabled", "auth_disabled"),
        ("rate_limit_enabled", "rate_limit_disabled"),
        ("kms_strict_mode", "kms_strict_disabled"),
        ("url_fetch_guard_enabled", "url_fetch_guard_disabled"),
        ("compliance_enabled", "compliance_disabled"),
        ("prompt_injection_guard_enabled", "prompt_injection_guard_disabled"),
        ("memory_poisoning_guard_enabled", "memory_poisoning_guard_disabled"),
    ):
        if not bool(getattr(settings, attr, False)):
            error(code, f"{attr} must be true in production")

    if bool(getattr(settings, "auth_enabled", False)) and not (
        getattr(settings, "brainid_oidc_issuer", None)
        and getattr(settings, "brainid_oidc_client_id", None)
        and getattr(settings, "brainid_oidc_client_secret", None)
    ):
        error("brainid_oidc_incomplete", "BrainID OIDC issuer/client credentials must be configured")

    if bool(getattr(settings, "url_fetch_allow_localhost", True)):
        error("url_fetch_localhost_allowed", "MEMORY_GATEWAY_URL_FETCH_ALLOW_LOCALHOST must be false")

    kms_backend = str(getattr(settings, "kms_backend", "local") or "local").strip().casefold()
    if kms_backend == "local":
        error("kms_backend_local", "MEMORY_GATEWAY_KMS_BACKEND must not be local in production")
    elif kms_backend == "env":
        if not (os.getenv("MEMORY_GATEWAY_API_KEY_PEPPER") or os.getenv("API_KEY_PEPPER")):
            error("kms_pepper_missing", "env KMS requires MEMORY_GATEWAY_API_KEY_PEPPER or API_KEY_PEPPER")
    elif kms_backend == "vault":
        if not getattr(settings, "kms_vault_url", None) or not getattr(settings, "kms_vault_token", None):
            error("kms_vault_config_missing", "vault KMS requires KMS_VAULT_URL and KMS_VAULT_TOKEN")
        elif importlib.util.find_spec("hvac") is None:
            error("kms_vault_dependency_missing", "vault KMS requires the optional hvac dependency")
    else:
        error("kms_backend_unsupported", "MEMORY_GATEWAY_KMS_BACKEND must be env or vault in production")

    if bool(getattr(settings, "webhook_enabled", False)) and not getattr(settings, "webhook_signing_secret", None):
        error("webhook_signing_secret_missing", "webhook_enabled requires MEMORY_GATEWAY_WEBHOOK_SIGNING_SECRET")

    provider = str(getattr(settings, "provider", "mock") or "mock").strip().casefold()
    if provider == "mock":
        warn("mock_provider", "provider is still mock")
    elif not getattr(settings, "callback_signing_secret", None):
        warn("callback_signing_secret_missing", "real providers should configure a callback signing secret")
    mock_media_nodes = sorted(
        name
        for name in (
            "preprocess_backend",
            "scene_backend",
            "keyframe_backend",
            "ocr_backend",
            "asr_backend",
            "caption_backend",
            "summary_backend",
            "embedding_backend",
            "video_fingerprinter",
        )
        if str(getattr(settings, name, "mock") or "mock").strip().casefold() == "mock"
    )
    if mock_media_nodes:
        warn(
            "mock_media",
            "media backend is still mock: " + ", ".join(mock_media_nodes),
        )
    if str(getattr(settings, "quality_backend", "rule") or "rule").strip().casefold() == "rule" or str(getattr(settings, "quality_judge", "mock") or "mock").strip().casefold() == "mock":
        warn("rule_quality", "quality evaluator/judge is still rule or mock")
    task_engine = str(getattr(settings, "task_engine", "synchronous") or "synchronous").strip().casefold()
    if task_engine != "durable":
        warn("synchronous_task_engine", "task engine is not durable; use MEMORY_GATEWAY_TASK_ENGINE=durable for production workers")
    if str(getattr(settings, "object_store", "local") or "local").strip().casefold() == "local":
        warn("local_object_store", "object store is local; use a shared object store for production")
    if not bool(getattr(settings, "policy_engine_enabled", False)):
        warn("policy_engine_disabled", "policy engine is disabled")
    if not getattr(settings, "redis_url", None):
        warn("redis_url_missing", "REDIS_URL is not configured; caches/rate limit may fall back to process memory")

    errors.sort(key=lambda finding: finding.code)
    warnings.sort(key=lambda finding: finding.code)
    return ProductionPreflightReport(
        profile=profile,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


__all__ = [
    "PreflightFinding",
    "ProductionPreflightReport",
    "evaluate_production_preflight",
    "evaluate_production_readiness",
    "is_production_profile",
]
