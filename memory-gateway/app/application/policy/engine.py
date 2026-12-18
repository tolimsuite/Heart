"""V4-4 policy engine: versioned policy files, validation, dry-run, activation, rollback."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Mapping

from app.domain.errors import NotFoundError, ValidationError
from app.domain.ids import iso_now, new_id

DEFAULT_POLICY_SPECS: dict[str, dict[str, Any]] = {
    "quality": {
        "version": "builtin-1.0.0",
        "config": {
            "quality_pass_threshold": 0.8,
            "quality_suspect_threshold": 0.65,
            "failure_mode_retry_actions": {
                "违和感": "rewrite_prompt",
                "错位": "split_scene",
                "音画不同步": "regenerate_audio",
                "穿模": "change_seed",
                "闪烁": "reduce_motion",
                "字幕乱码": "re_align_subtitle",
                "文本幻觉/格式错误": "rewrite_prompt",
                "图像畸变/OCR乱码": "local_rerun",
                "音频噪声/静音/时长不匹配": "regenerate_audio",
                "跨模态不一致": "split_scene",
                "拆解产物低质": "local_rerun",
                "内容安全风险": "human_review",
            },
        },
    },
    "dedup": {
        "version": "builtin-1.0.0",
        "config": {
            "duplicate_threshold": 0.9,
            "suspect_threshold": 0.75,
            "text_duplicate_threshold": 0.9,
            "file_duplicate_enabled": True,
            "video_segment_threshold": 0.85,
            "semantic_duplicate_threshold": 0.92,
            "semantic_suspect_threshold": 0.78,
        },
    },
    "memory": {
        "version": "builtin-1.0.0",
        "config": {
            "ttl_days": {
                "working_memory": 1,
                "session_memory": 7,
                "user_profile": 365,
                "project_memory": 90,
                "knowledge_memory": 180,
                "artifact_memory": 30,
                "negative_memory": 30,
            },
            "confidence_quarantine_threshold": 0.55,
            "pollution_quarantine_threshold": 0.65,
            "promotion_min_confidence": 0.5,
            "poison_guard_enabled": True,
            "poison_risk_threshold": 0.7,
            "batch_write_threshold": 20,
        },
    },
    "safety": {
        "version": "builtin-1.0.0",
        "config": {
            "prompt_injection_guard_enabled": True,
            "memory_poisoning_guard_enabled": True,
            "url_fetch_guard_enabled": True,
            "allowed_hosts": ["localhost", "127.0.0.1"],
            "stream_moderation_enabled": False,
            "stream_chunk_size": 512,
            "virus_scan_enabled": False,
        },
    },
    "quota": {
        "version": "builtin-1.0.0",
        "config": {
            "rate_limit_rpm": 600,
            "quota_max_tokens": 1_000_000,
            "quota_max_duration_ms": 3_600_000,
            "quota_max_calls": 10_000,
            "model_routing_strategy": "weighted",
            "model_routing_enabled": False,
        },
    },
}


def _merge_dicts(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
            merged[key] = _merge_dicts(merged[key], value)
        else:
            merged[key] = value
    return merged


def _diff_fields(left: Mapping[str, Any], right: Mapping[str, Any], prefix: str = "") -> list[str]:
    changed: list[str] = []
    for key in sorted(set(left) | set(right)):
        path = f"{prefix}.{key}" if prefix else str(key)
        lv = left.get(key)
        rv = right.get(key)
        if isinstance(lv, Mapping) and isinstance(rv, Mapping):
            changed.extend(_diff_fields(lv, rv, path))
        elif lv != rv:
            changed.append(path)
    return changed


class PolicyEngine:
    def __init__(
        self,
        db: Any,
        settings: Any,
        *,
        audit: Any | None = None,
        metrics: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit
        self.metrics = metrics
        self.enabled = bool(getattr(settings, "policy_engine_enabled", True))
        self.degraded = False
        self.degradation_reasons: list[str] = []
        self.file_policies: dict[str, dict[str, Any]] = {}
        self.file_source = "builtin"
        raw_dir = str(getattr(settings, "policy_dir", "configs/policies") or "configs/policies")
        path = Path(raw_dir)
        if not path.is_absolute():
            candidate = Path(getattr(settings, "base_dir", Path.cwd())) / path
            repo_candidate = Path(__file__).resolve().parents[3] / path
            path = candidate if candidate.exists() else (repo_candidate if repo_candidate.exists() else candidate)
        self.policy_dir = path
        self.reload()

    # -- loading/validation -------------------------------------------
    def _degrade(self, reason: str) -> None:
        self.degraded = True
        if reason not in self.degradation_reasons:
            self.degradation_reasons.append(reason)

    @staticmethod
    def _load_yaml(text: str) -> Any:
        import yaml  # lazy optional dependency

        return yaml.safe_load(text)

    def _read_policy_file(self, path: Path) -> dict[str, Any] | None:
        try:
            text = path.read_text(encoding="utf-8")
            if path.suffix.lower() in {".yaml", ".yml"}:
                document = self._load_yaml(text)
            else:
                document = json.loads(text)
            if not isinstance(document, dict):
                raise ValueError("policy document must be an object")
            return document
        except Exception as exc:
            self._degrade(f"policy_load_failed:{path.name}:{type(exc).__name__}")
            return None

    def _validate_config(self, name: str, config: Any) -> list[str]:
        errors: list[str] = []
        if not isinstance(config, dict):
            return ["config must be an object"]
        if name == "quality":
            for key in ("quality_pass_threshold", "quality_suspect_threshold"):
                if key in config and not isinstance(config[key], (int, float)):
                    errors.append(f"{key} must be a number")
                elif key in config and not 0 <= float(config[key]) <= 1:
                    errors.append(f"{key} must be within 0..1")
            if "failure_mode_retry_actions" in config and not isinstance(config["failure_mode_retry_actions"], dict):
                errors.append("failure_mode_retry_actions must be an object")
        elif name == "dedup":
            for key in (
                "duplicate_threshold", "suspect_threshold", "text_duplicate_threshold",
                "video_segment_threshold", "semantic_duplicate_threshold", "semantic_suspect_threshold",
            ):
                if key in config and (not isinstance(config[key], (int, float)) or not 0 <= float(config[key]) <= 1):
                    errors.append(f"{key} must be within 0..1")
            dup = config.get("semantic_duplicate_threshold", 0.92)
            sus = config.get("semantic_suspect_threshold", 0.78)
            if isinstance(dup, (int, float)) and isinstance(sus, (int, float)) and sus > dup:
                errors.append("semantic_suspect_threshold must be <= semantic_duplicate_threshold")
        elif name == "memory":
            ttl = config.get("ttl_days")
            if ttl is not None:
                if not isinstance(ttl, dict) or any(not isinstance(v, (int, float)) or v <= 0 for v in ttl.values()):
                    errors.append("ttl_days must map memory types to positive numbers")
            for key in ("confidence_quarantine_threshold", "pollution_quarantine_threshold", "poison_risk_threshold"):
                if key in config and (not isinstance(config[key], (int, float)) or not 0 <= float(config[key]) <= 1):
                    errors.append(f"{key} must be within 0..1")
            if "batch_write_threshold" in config and (not isinstance(config["batch_write_threshold"], int) or config["batch_write_threshold"] < 1):
                errors.append("batch_write_threshold must be a positive integer")
        elif name == "safety":
            for key in ("prompt_injection_guard_enabled", "memory_poisoning_guard_enabled", "url_fetch_guard_enabled", "stream_moderation_enabled", "virus_scan_enabled"):
                if key in config and not isinstance(config[key], bool):
                    errors.append(f"{key} must be a boolean")
            if "allowed_hosts" in config and not isinstance(config["allowed_hosts"], list):
                errors.append("allowed_hosts must be a list")
            if "stream_chunk_size" in config and (not isinstance(config["stream_chunk_size"], int) or config["stream_chunk_size"] < 1):
                errors.append("stream_chunk_size must be a positive integer")
        elif name == "quota":
            if "rate_limit_rpm" in config and (not isinstance(config["rate_limit_rpm"], int) or config["rate_limit_rpm"] < 1):
                errors.append("rate_limit_rpm must be a positive integer")
            for key in ("quota_max_tokens", "quota_max_duration_ms", "quota_max_calls"):
                if key in config and not isinstance(config[key], int):
                    errors.append(f"{key} must be an integer")
        return errors

    def reload(self) -> None:
        self.file_policies = {}
        self.degraded = False
        self.degradation_reasons = []
        if not self.policy_dir.exists() or not self.policy_dir.is_dir():
            self._degrade("policy_dir_missing")
            return
        found: dict[str, dict[str, Any]] = {}
        for path in sorted(self.policy_dir.iterdir()):
            if not path.is_file() or path.suffix.lower() not in {".json", ".yaml", ".yml"}:
                continue
            document = self._read_policy_file(path)
            if not document:
                continue
            name = str(document.get("name") or path.stem).strip()
            if name not in DEFAULT_POLICY_SPECS:
                continue
            version = str(document.get("version") or "1.0.0")
            config = document.get("config")
            errors = self._validate_config(name, config)
            if errors:
                self._degrade("policy_invalid:" + name + ":" + ";".join(errors)[:160])
                continue
            found[name] = {"version": version, "config": dict(config), "source": "file"}
        self.file_policies = found
        if found:
            self.file_source = "file"

    def _default_policy(self, name: str) -> dict[str, Any]:
        if name in self.file_policies:
            return dict(self.file_policies[name])
        spec = DEFAULT_POLICY_SPECS[name]
        return {"version": spec["version"], "config": copy.deepcopy(spec["config"]), "source": "builtin"}

    # -- DB active lookup ---------------------------------------------
    def _key(self, tenant_id: str | None, scope: str | None = None) -> str:
        if str(scope or "").casefold() == "global":
            return "__global__"
        return str(tenant_id or "__global__")

    def _active_row(self, name: str, key: str) -> dict[str, Any] | None:
        try:
            return self.db.fetchone(
                "SELECT * FROM policy_version WHERE name = ? AND tenant_id = ? "
                "AND status = 'active' ORDER BY activated_at DESC, created_at DESC LIMIT 1",
                (name, key),
            )
        except Exception:
            return None

    def _parse_row(self, row: Mapping[str, Any]) -> dict[str, Any]:
        try:
            config = json.loads(row.get("config_json") or "{}")
        except (TypeError, ValueError):
            config = {}
        return {
            "id": row.get("id"),
            "tenant_id": row.get("tenant_id"),
            "name": row.get("name"),
            "version": row.get("version"),
            "config": config if isinstance(config, dict) else {},
            "status": row.get("status"),
            "source": row.get("source"),
            "created_by": row.get("created_by"),
            "created_at": row.get("created_at"),
            "activated_at": row.get("activated_at"),
        }

    def _versions(self, name: str, key: str) -> list[dict[str, Any]]:
        try:
            rows = self.db.fetchall(
                "SELECT * FROM policy_version WHERE name = ? AND tenant_id = ? "
                "ORDER BY created_at DESC",
                (name, key),
            )
        except Exception:
            rows = []
        return [self._parse_row(row) for row in rows]

    def get_policy(
        self, name: str, tenant_id: str | None = "__global__", *, include_versions: bool = False
    ) -> dict[str, Any]:
        if name not in DEFAULT_POLICY_SPECS:
            raise NotFoundError("policy not found", details={"name": name})
        tenant_key = self._key(tenant_id)
        row = self._active_row(name, tenant_key)
        source = "tenant_db" if row and tenant_key != "__global__" else ("global_db" if row else None)
        if row is None and tenant_key != "__global__":
            row = self._active_row(name, "__global__")
            source = "global_db" if row else None
        default = self._default_policy(name)
        base_config = dict(default["config"])
        if row:
            override = self._parse_row(row)["config"]
            effective = _merge_dicts(base_config, override)
            version = self._parse_row(row)["version"]
        else:
            effective = base_config
            version = default["version"]
            source = default.get("source", "builtin")
        result = {
            "name": name,
            "version": version,
            "tenant_id": tenant_key,
            "config": effective,
            "source": source,
            "enabled": self.enabled,
            "degraded": self.degraded,
            "degradation_reason": ";".join(self.degradation_reasons) or None,
            "default_version": default["version"],
            "default_config": base_config,
        }
        if include_versions:
            result["versions"] = self._versions(name, tenant_key)
            try:
                result["activations"] = [
                    dict(item)
                    for item in self.db.fetchall(
                        "SELECT * FROM policy_activation WHERE name = ? AND tenant_id = ? "
                        "ORDER BY created_at DESC LIMIT 50",
                        (name, tenant_key),
                    )
                ]
            except Exception:
                result["activations"] = []
        return result

    def list_policies(self, tenant_id: str | None = "__global__") -> dict[str, Any]:
        items = [self.get_policy(name, tenant_id) for name in DEFAULT_POLICY_SPECS]
        return {
            "enabled": self.enabled,
            "degraded": self.degraded,
            "degradation_reason": ";".join(self.degradation_reasons) or None,
            "policy_dir": str(self.policy_dir),
            "count": len(items),
            "items": items,
        }

    def validate_policy(self, name: str, config: Any = None, *, version: str | None = None, tenant_id: str | None = "__global__") -> dict[str, Any]:
        if name not in DEFAULT_POLICY_SPECS:
            raise NotFoundError("policy not found", details={"name": name})
        base = self.get_policy(name, tenant_id)["config"]
        if config is None:
            merged = base
        elif not isinstance(config, dict):
            return {"valid": False, "name": name, "version": version, "errors": ["config must be an object"]}
        else:
            merged = _merge_dicts(base, config)
        errors = self._validate_config(name, merged)
        return {
            "valid": not errors,
            "name": name,
            "version": version or self.get_policy(name, tenant_id)["version"],
            "errors": errors,
            "config": merged if not errors else None,
        }

    def dry_run(
        self,
        name: str,
        tenant_id: str | None = "__global__",
        *,
        config: dict[str, Any] | None = None,
        version: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if name not in DEFAULT_POLICY_SPECS:
            raise NotFoundError("policy not found", details={"name": name})
        current = self.get_policy(name, tenant_id)
        base = self.get_policy(name, "__global__")["config"]
        candidate_config = _merge_dicts(base, config or {})
        errors = self._validate_config(name, candidate_config)
        changed = _diff_fields(current["config"], candidate_config) if not errors else []
        evaluation = {
            "name": name,
            "tenant_id": self._key(tenant_id),
            "current_version": current["version"],
            "candidate_version": version or current["version"],
            "current_config": current["config"],
            "candidate_config": candidate_config if not errors else None,
            "validation_errors": errors,
            "valid": not errors,
            "changed_fields": changed,
            "would_change": bool(changed) and not errors,
            "dry_run": True,
            "applied": False,
            "context": dict(context or {}),
        }
        return evaluation

    def activate(
        self,
        name: str,
        tenant_id: str | None,
        *,
        version: str | None = None,
        config: dict[str, Any] | None = None,
        actor: str = "policy-admin",
        reason: str | None = None,
        scope: str | None = None,
        dry_run: bool = False,
        force: bool = False,
        _action: str = "activate",
    ) -> dict[str, Any]:
        if name not in DEFAULT_POLICY_SPECS:
            raise NotFoundError("policy not found", details={"name": name})
        key = self._key(tenant_id, scope)
        current = self.get_policy(name, tenant_id if key != "__global__" else "__global__")
        # Resolve candidate config from body, stored version, or file version.
        candidate_config = config
        resolved_version = version or current["version"]
        if candidate_config is None:
            row = None
            try:
                row = self.db.fetchone(
                    "SELECT * FROM policy_version WHERE tenant_id = ? AND name = ? AND version = ?",
                    (key, name, resolved_version),
                )
            except Exception:
                row = None
            if row:
                candidate_config = self._parse_row(row)["config"]
            elif resolved_version == self._default_policy(name)["version"]:
                candidate_config = self._default_policy(name)["config"]
            else:
                raise ValidationError(
                    "policy version not found",
                    details={"name": name, "version": resolved_version},
                )
        else:
            current_global = self.get_policy(name, "__global__")["config"]
            candidate_config = _merge_dicts(current_global, candidate_config)
        validation = self.validate_policy(name, candidate_config, version=resolved_version, tenant_id=tenant_id)
        if validation["errors"]:
            raise ValidationError("invalid policy", details={"errors": validation["errors"], "name": name})
        if dry_run or bool(getattr(self.settings, "policy_dry_run", False)) and not force:
            evaluation = self.dry_run(
                name, tenant_id, config=candidate_config, version=resolved_version
            )
            evaluation["dry_run_reason"] = "requested" if dry_run else "policy_dry_run_enabled"
            return evaluation
        now = iso_now()
        previous = self._active_row(name, key)
        previous_version = previous.get("version") if previous else None
        existing = self.db.fetchone(
            "SELECT * FROM policy_version WHERE tenant_id = ? AND name = ? AND version = ?",
            (key, name, resolved_version),
        )
        if existing:
            self.db.execute(
                "UPDATE policy_version SET config_json = ?, enabled = 1, source = ?, "
                "created_by = ?, activated_at = ? WHERE id = ?",
                (
                    json.dumps(candidate_config, ensure_ascii=False, default=str),
                    "activation",
                    actor,
                    now,
                    existing["id"],
                ),
            )
            policy_id = existing["id"]
        else:
            policy_id = new_id("policy")
            self.db.execute(
                """
                INSERT INTO policy_version
                  (id, tenant_id, name, version, enabled, config_json, status,
                   source, created_by, created_at, activated_at)
                VALUES (?, ?, ?, ?, 1, ?, 'candidate', 'activation', ?, ?, ?)
                """,
                (
                    policy_id, key, name, resolved_version,
                    json.dumps(candidate_config, ensure_ascii=False, default=str),
                    actor, now, now,
                ),
            )
        if previous and previous.get("id") != policy_id:
            self.db.execute(
                "UPDATE policy_version SET status = 'inactive' WHERE id = ?",
                (previous["id"],),
            )
        self.db.execute(
            "UPDATE policy_version SET status = 'active', activated_at = ? WHERE id = ?",
            (now, policy_id),
        )
        self.db.execute(
            """
            INSERT INTO policy_activation
              (id, tenant_id, name, action, from_version, to_version, actor,
               reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_id("policyact"), key, name, _action, previous_version,
                resolved_version, actor, reason, now,
            ),
        )
        if self.audit is not None:
            try:
                self.audit.log(
                    "policy.rolled_back" if _action == "rollback" else "policy.activated",
                    tenant_id=tenant_id or key,
                    user_id=actor,
                    trace_id=policy_id,
                    resource_type="policy_version",
                    resource_id=policy_id,
                    status="ok",
                    detail={
                        "name": name,
                        "tenant_scope": key,
                        "from_version": previous_version,
                        "to_version": resolved_version,
                        "action": _action,
                        "reason": reason,
                    },
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("policy.activated", name=name)
            except Exception:
                pass
        result = self.get_policy(name, tenant_id if key != "__global__" else "__global__", include_versions=True)
        result["activated"] = True
        result["previous_version"] = previous_version
        result["action"] = _action
        result["dry_run"] = False
        return result

    def rollback(
        self,
        name: str,
        tenant_id: str | None,
        *,
        version: str | None = None,
        actor: str = "policy-admin",
        reason: str | None = None,
        scope: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        if name not in DEFAULT_POLICY_SPECS:
            raise NotFoundError("policy not found", details={"name": name})
        key = self._key(tenant_id, scope)
        current = self._active_row(name, key)
        if not current:
            current = self._active_row(name, "__global__")
            key = "__global__"
        current_version = current.get("version") if current else None
        target_version = version
        if not target_version:
            try:
                latest = self.db.fetchone(
                    "SELECT * FROM policy_activation WHERE name = ? AND tenant_id = ? "
                    "ORDER BY created_at DESC LIMIT 1",
                    (name, key),
                )
            except Exception:
                latest = None
            if latest:
                target_version = latest.get("from_version")
        if not target_version or target_version == current_version:
            raise ValidationError("no previous policy version to roll back to")
        row = self.db.fetchone(
            "SELECT * FROM policy_version WHERE tenant_id = ? AND name = ? AND version = ?",
            (key, name, target_version),
        )
        if row:
            config = self._parse_row(row)["config"]
        elif target_version == self._default_policy(name)["version"]:
            config = self._default_policy(name)["config"]
        else:
            raise ValidationError("rollback target version not found", details={"version": target_version})
        return self.activate(
            name,
            tenant_id if key != "__global__" else "__global__",
            version=target_version,
            config=config,
            actor=actor,
            reason=reason or "explicit rollback",
            scope=scope if key == "__global__" else None,
            force=force,
            _action="rollback",
        )

    def get_effective_config(self, name: str, tenant_id: str | None) -> dict[str, Any]:
        try:
            return self.get_policy(name, tenant_id)["config"]
        except Exception:
            if name in DEFAULT_POLICY_SPECS:
                return copy.deepcopy(DEFAULT_POLICY_SPECS[name]["config"])
            return {}

    def metrics_summary(self) -> dict[str, Any]:
        try:
            versions = self.db.fetchone("SELECT COUNT(*) AS n FROM policy_version") or {}
            active = self.db.fetchone("SELECT COUNT(*) AS n FROM policy_version WHERE status = 'active'") or {}
        except Exception:
            versions, active = {}, {}
        return {
            "enabled": self.enabled,
            "degraded": self.degraded,
            "degradation_reason": ";".join(self.degradation_reasons) or None,
            "versions": int(versions.get("n") or 0),
            "active": int(active.get("n") or 0),
        }


__all__ = ["DEFAULT_POLICY_SPECS", "PolicyEngine"]
