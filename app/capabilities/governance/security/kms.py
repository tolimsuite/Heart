"""V4-3 unified KMS/Vault secret-access interface with optional lazy vault."""

from __future__ import annotations

import importlib.util
import os
from typing import Any


class KmsError(RuntimeError):
    pass


class KmsService:
    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.requested = str(getattr(settings, "kms_backend", "local") or "local").strip().casefold()
        self.strict = bool(getattr(settings, "kms_strict_mode", False))

    def status(self) -> dict[str, Any]:
        if self.requested == "local":
            return {"requested": "local", "effective": "local", "degraded": False, "reason": None, "strict": self.strict}
        if self.requested == "env":
            return {"requested": "env", "effective": "env", "degraded": False, "reason": None, "strict": self.strict}
        if self.requested == "vault":
            url = getattr(self.settings, "kms_vault_url", None)
            token = getattr(self.settings, "kms_vault_token", None)
            if not url or not token:
                return {"requested": "vault", "effective": "local", "degraded": True, "reason": "missing_credentials:vault", "strict": self.strict}
            if importlib.util.find_spec("hvac") is None:
                return {"requested": "vault", "effective": "local", "degraded": True, "reason": "missing_dependency:hvac", "strict": self.strict}
            return {"requested": "vault", "effective": "vault", "degraded": False, "reason": None, "strict": self.strict}
        return {"requested": self.requested, "effective": "local", "degraded": True, "reason": f"unsupported_kms_backend:{self.requested}", "strict": self.strict}

    def _vault_read(self, reference: str) -> dict[str, Any]:
        url = getattr(self.settings, "kms_vault_url", None)
        token = getattr(self.settings, "kms_vault_token", None)
        if not url or not token:
            return {"value": None, "degraded": True, "reason": "missing_credentials:vault", "backend": "local"}
        if importlib.util.find_spec("hvac") is None:
            return {"value": None, "degraded": True, "reason": "missing_dependency:hvac", "backend": "local"}
        try:
            import hvac  # type: ignore  # lazy optional dependency

            client = hvac.Client(url=str(url), token=str(token), timeout=2)
            path = reference.split(":", 1)[1] if ":" in reference else reference
            field = None
            if "#" in path:
                path, field = path.split("#", 1)
            secret = client.secrets.kv.v2.read_secret_version(path=path)
            data = secret.get("data", {}).get("data", {}) if isinstance(secret, dict) else {}
            value = data.get(field) if field else (next(iter(data.values()), None) if data else None)
            return {"value": value, "degraded": False, "reason": None, "backend": "vault"}
        except Exception as exc:
            return {"value": None, "degraded": True, "reason": f"vault_read_failed:{type(exc).__name__}", "backend": "local"}

    def get_secret(self, reference: str) -> dict[str, Any]:
        ref = str(reference or "").strip()
        if not ref:
            return {"value": None, "degraded": True, "reason": "empty_secret_reference", "backend": self.requested}
        backend = self.requested
        if backend == "vault" and ref.startswith("vault:"):
            return self._vault_read(ref)
        name = ref
        if ref.startswith("env:"):
            name = ref.split(":", 1)[1]
        value = os.getenv(name)
        if value is None:
            return {
                "value": None,
                "degraded": True,
                "reason": f"missing_env:{name if not any(word in name.upper() for word in ("TOKEN", "SECRET", "KEY", "PASSWORD")) else "redacted"}",
                "backend": "env" if backend in {"env", "local"} else backend,
            }
        return {"value": value, "degraded": False, "reason": None, "backend": backend if backend in {"env", "local"} else "env"}

    def require_secret(self, reference: str) -> str:
        result = self.get_secret(reference)
        value = result.get("value")
        if value is None or result.get("degraded"):
            if self.strict:
                raise KmsError(str(result.get("reason") or "kms_secret_unavailable"))
            raise KmsError("kms_secret_unavailable")
        return str(value)


__all__ = ["KmsError", "KmsService"]
