from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from app.core.observability.logging import redact_mapping
from app.core.observability.tracing import current_trace_id
from app.domain.errors import ConflictError, GatewayError, NotFoundError, ValidationError
from app.domain.ids import iso_now
from app.domain.models.model_registry import ModelEntry


_SUPPORTED_PROTOCOLS = frozenset(
    {
        "tokenhub-video",
        "tokenhub-image",
        "tokenhub-audio",
        "tokenhub-3d",
        "openai-compatible-text",
        "openai-compatible-embedding",
    }
)
_PARAMETER_TYPES = frozenset({"string", "number", "integer", "boolean", "array", "object"})
_STATUSES = frozenset({"active", "disabled"})
_GENERATE_MODES = frozenset(
    {
        "text_to_video",
        "chat",
        "3d_generation",
        "text_to_image",
        "image_to_image",
        "3d_texture",
        "translation",
        "multimodal_understanding",
        "roleplay",
        "3d_edit",
        "3d_animation",
        "speech_to_text",
        "simultaneous_interpretation",
        "voice_chat",
        "text_to_speech",
        "multimodal_embedding",
        "text_embedding",
        "image_to_video",
        "omni_video",
        "motion_control",
        "text_to_music",
        "first_last_frame_to_video",
        "reference_to_video",
        "previs_video",
        "dubbing",
        "motion_generation",
    }
)
_ROUTE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,199}$")
_PATH_ALIASES = {
    "generate_mode": "generateMode",
    "default_capability": "defaultCapability",
    "evidence_status": "evidenceStatus",
    "source_urls": "sourceUrls",
    "upstream_model": "upstreamModel",
    "api_suffix": "apiSuffix",
    "api_version": "apiVersion",
    "task_query_suffix": "taskQuerySuffix",
    "default_binding": "defaultBinding",
    "fixed_parameters": "fixedParameters",
    "parameter_mapping": "parameterMapping",
}


def _issue(path: str, message: str, code: str) -> dict[str, str]:
    return {"path": path, "message": message, "code": code}


def _path_text(loc: tuple[Any, ...]) -> str:
    parts = [str(part) for part in loc if str(part) not in {"body", "query", "path"}]
    return ".".join(_PATH_ALIASES.get(part, part) for part in parts)


class ModelRegistryAdminService:
    """Admin model-registry CRUD, validation, merge metadata and audit."""

    def __init__(
        self,
        db: Any,
        registry_store: Any,
        *,
        audit: Any = None,
        harness_admin: Any = None,
        provider_registry: Any = None,
        adapter_factory: Any = None,
    ) -> None:
        self.db = db
        self.registry_store = registry_store
        self.audit = audit
        self.harness_admin = harness_admin
        self.provider_registry = provider_registry
        self.adapter_factory = adapter_factory

    def _valid_harness_products(self) -> set[str]:
        products: set[str] = {"seedance_mock"}
        if self.harness_admin is not None:
            for profile in self.harness_admin.list_profiles():
                product = str(profile.get("product") or "").strip()
                if product:
                    products.add(product)
        for entry in self.registry_store.base_snapshot.models:
            product = str(entry.harness_product or "").strip()
            if product:
                products.add(product)
        return products

    def _pydantic_errors(self, exc: PydanticValidationError) -> list[dict[str, str]]:
        issues: list[dict[str, str]] = []
        for error in exc.errors():
            path = _path_text(tuple(error.get("loc") or ())) or "model"
            issues.append(
                _issue(
                    path,
                    str(error.get("msg") or "invalid value"),
                    str(error.get("type") or "invalid"),
                )
            )
        return issues

    def _semantic_errors(
        self, entry: ModelEntry, *, mode: str, check_route_key: bool = True
    ) -> list[dict[str, str]]:
        issues: list[dict[str, str]] = []
        route_key = str(entry.route_key or "").strip()
        if not _ROUTE_KEY_RE.fullmatch(route_key):
            issues.append(_issue("route_key", "route_key has an invalid format", "invalid_route_key"))
        for field in ("provider", "model_name", "vendor", "modality", "task"):
            if not str(getattr(entry, field, "") or "").strip():
                issues.append(_issue(field, f"{field} is required", "missing"))
        if str(entry.status or "").strip().casefold() not in _STATUSES:
            issues.append(_issue("status", "status must be active or disabled", "invalid_status"))
        if not str(entry.harness_product or "").strip():
            issues.append(_issue("harness_product", "harness_product is required", "missing"))
        else:
            valid_products = self._valid_harness_products()
            if str(entry.harness_product).strip() not in valid_products:
                issues.append(
                    _issue(
                        "harness_product",
                        "harness_product must reference an existing harness profile",
                        "unknown_harness_product",
                    )
                )
        definitions = entry.capability_definitions
        enabled_definitions = [item for item in definitions if item.enabled]
        if not definitions:
            issues.append(_issue("capability_definitions", "at least one capability is required", "missing"))
        elif not enabled_definitions:
            issues.append(_issue("capability_definitions", "at least one enabled capability is required", "missing"))
        for d_index, definition in enumerate(definitions):
            prefix = f"capability_definitions.{d_index}"
            if not str(definition.code or "").strip():
                issues.append(_issue(f"{prefix}.code", "capability code is required", "missing"))
            generate_mode = str(definition.generate_mode or "").strip()
            if generate_mode not in _GENERATE_MODES:
                issues.append(
                    _issue(
                        f"{prefix}.generateMode",
                        "generateMode is not supported",
                        "invalid_generate_mode",
                    )
                )
            names: set[str] = set()
            for p_index, parameter in enumerate(definition.parameters):
                if not isinstance(parameter, dict):
                    issues.append(_issue(f"{prefix}.parameters.{p_index}", "parameter must be an object", "invalid"))
                    continue
                name = str(parameter.get("name") or "").strip()
                if not name:
                    issues.append(_issue(f"{prefix}.parameters.{p_index}.name", "parameter name is required", "missing"))
                elif name.casefold() in names:
                    issues.append(_issue(f"{prefix}.parameters.{p_index}.name", "parameter name must be unique", "duplicate"))
                else:
                    names.add(name.casefold())
                parameter_type = str(parameter.get("type") or "").strip()
                if parameter_type not in _PARAMETER_TYPES:
                    issues.append(
                        _issue(
                            f"{prefix}.parameters.{p_index}.type",
                            "parameter type is not supported",
                            "invalid_parameter_type",
                        )
                    )
            for b_index, binding in enumerate(definition.bindings):
                protocol = str(binding.protocol or "").strip()
                if protocol not in _SUPPORTED_PROTOCOLS:
                    issues.append(
                        _issue(
                            f"{prefix}.bindings.{b_index}.protocol",
                            "binding protocol is not implemented by an existing adapter",
                            "unsupported_protocol",
                        )
                    )
        snapshot = self.registry_store.snapshot()
        existing = snapshot.by_route_key(route_key)
        if check_route_key and mode == "create" and existing:
            issues.append(_issue("route_key", "route_key already exists", "route_key_exists"))
        if check_route_key and mode == "update" and not existing:
            issues.append(_issue("route_key", "route_key does not exist", "route_key_not_found"))
        return issues

    def _validate(
        self, payload: dict[str, Any], *, mode: str, check_route_key: bool = True
    ) -> ModelEntry:
        try:
            entry = ModelEntry.model_validate(payload)
        except PydanticValidationError as exc:
            issues = self._pydantic_errors(exc)
            raise ValidationError(
                "model registry entry is invalid",
                details={"valid": False, "mode": mode, "errors": issues, "error_count": len(issues)},
            ) from exc
        entry.route_key = str(entry.route_key or "").strip()
        issues = self._semantic_errors(
            entry, mode=mode, check_route_key=check_route_key
        )
        if issues:
            raise ValidationError(
                "model registry entry is invalid",
                details={"valid": False, "mode": mode, "errors": issues, "error_count": len(issues)},
            )
        return entry

    @staticmethod
    def _summary(entry: ModelEntry, row: dict[str, Any] | None) -> dict[str, Any]:
        status = str(entry.status or "active")
        return {
            "route_key": entry.route_key,
            "provider": entry.provider,
            "vendor": entry.vendor,
            "model_name": entry.model_name,
            "display_name": getattr(entry, "display_name", None),
            "modality": entry.modality,
            "task": entry.task,
            "status": status,
            "enabled": bool(row.get("enabled")) if row is not None else status.casefold() == "active",
            "revision": int(row.get("revision") or 0) if row is not None else 0,
            "source": "database" if row is not None else "config",
            "capability_count": len([item for item in entry.capability_definitions if item.enabled]),
            "updated_by": row.get("updated_by") if row is not None else None,
            "updated_at": row.get("updated_at") if row is not None else None,
        }

    def list_entries(
        self,
        *,
        keyword: str | None = None,
        vendor: str | None = None,
        provider: str | None = None,
        modality: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        overrides = {
            str(row.get("route_key") or "").strip().casefold(): row
            for row in self.registry_store.overrides()
        }
        items: list[dict[str, Any]] = []
        keyword_key = str(keyword or "").strip().casefold()
        vendor_key = str(vendor or "").strip().casefold()
        provider_key = str(provider or "").strip().casefold()
        modality_key = str(modality or "").strip().casefold()
        status_key = str(status or "").strip().casefold()
        for entry in self.registry_store.snapshot().models:
            row = overrides.get(str(entry.route_key or entry.key).strip().casefold())
            summary = self._summary(entry, row)
            if keyword_key and keyword_key not in " ".join(
                str(summary.get(field) or "")
                for field in ("route_key", "provider", "vendor", "model_name", "display_name")
            ).casefold():
                continue
            if vendor_key and str(entry.vendor or "").strip().casefold() != vendor_key:
                continue
            if provider_key and str(entry.provider or "").strip().casefold() != provider_key:
                continue
            if modality_key and str(entry.modality or "").strip().casefold() != modality_key:
                continue
            if status_key and str(entry.status or "").strip().casefold() != status_key:
                continue
            items.append(summary)
        items.sort(key=lambda item: str(item.get("route_key") or ""))
        total = len(items)
        safe_page = max(1, int(page or 1))
        safe_size = max(1, min(200, int(page_size or 20)))
        start = (safe_page - 1) * safe_size
        page_items = items[start : start + safe_size]
        pages = (total + safe_size - 1) // safe_size if total else 0
        return {
            "items": page_items,
            "count": len(page_items),
            "total": total,
            "page": safe_page,
            "page_size": safe_size,
            "pages": pages,
        }

    def _find_entry(self, route_key: str) -> ModelEntry | None:
        entries = self.registry_store.by_route_key(route_key)
        return entries[0] if entries else None

    def get_entry(self, route_key: str) -> dict[str, Any]:
        entry = self._find_entry(route_key)
        if entry is None:
            raise NotFoundError("model registry entry not found", details={"route_key": route_key})
        row = self.registry_store.get_override(entry.route_key)
        return {
            "model": entry,
            "route_key": entry.route_key,
            "revision": int(row.get("revision") or 0) if row is not None else 0,
            "source": "database" if row is not None else "config",
            "enabled": bool(row.get("enabled")) if row is not None else str(entry.status).casefold() == "active",
            "overridden": row is not None,
            "created_by": row.get("created_by") if row is not None else None,
            "updated_by": row.get("updated_by") if row is not None else None,
            "created_at": row.get("created_at") if row is not None else None,
            "updated_at": row.get("updated_at") if row is not None else None,
        }

    def validate_payload(
        self, payload: dict[str, Any], *, mode: str = "create"
    ) -> dict[str, Any]:
        entry = self._validate(payload, mode=mode)
        return {
            "valid": True,
            "mode": mode,
            "normalized": entry,
            "errors": [],
            "warnings": [],
        }

    def _sync_provider_adapters(self) -> None:
        if self.provider_registry is None or self.adapter_factory is None:
            return
        known = {entry.provider.casefold() for entry in self.registry_store.snapshot().models}
        for provider in sorted(known):
            if self.provider_registry.find(provider) is None:
                self.provider_registry.register(self.adapter_factory(provider))

    def _audit(
        self,
        action: str,
        *,
        route_key: str,
        revision: int,
        actor: str,
        tenant_id: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        if self.audit is None:
            return
        self.audit.log(
            action,
            tenant_id=tenant_id or "platform",
            user_id=actor,
            trace_id=current_trace_id() or "admin-model-registry",
            resource_type="model_registry",
            resource_id=route_key,
            detail={"route_key": route_key, "revision": revision, **(detail or {})},
        )

    def _insert_override(
        self, entry: ModelEntry, *, actor: str, route_key: str
    ) -> dict[str, Any]:
        try:
            return self.registry_store.insert_override(entry, actor=actor)
        except Exception:
            if self.registry_store.get_override(route_key) is not None:
                raise ConflictError(
                    "route_key already exists", details={"route_key": route_key}
                ) from None
            raise

    def create_entry(
        self, payload: dict[str, Any], *, actor: str, tenant_id: str
    ) -> dict[str, Any]:
        entry = self._validate(payload, mode="create", check_route_key=False)
        existing = self._find_entry(entry.route_key)
        if existing is not None:
            row = self.registry_store.get_override(entry.route_key)
            raise ConflictError(
                "route_key already exists",
                details={
                    "route_key": entry.route_key,
                    "revision": int(row.get("revision") or 0) if row is not None else 0,
                },
            )
        previous_registry_version = self.registry_store.version
        row = self._insert_override(entry, actor=actor, route_key=entry.route_key)
        self.registry_store.reload(record_change=False)
        self._sync_provider_adapters()
        revision = int(row.get("revision") or 1)
        self.registry_store.record_admin_change(
            entry.route_key,
            "created",
            actor=actor,
            detail={
                "override_revision": revision,
                "previous_registry_version": previous_registry_version,
                "status": entry.status,
            },
        )
        self._audit(
            "admin.model_registry.created",
            route_key=entry.route_key,
            revision=revision,
            actor=actor,
            tenant_id=tenant_id,
            detail={"status": entry.status, "source": "database"},
        )
        return self.get_entry(entry.route_key)

    def update_entry(
        self,
        route_key: str,
        payload: dict[str, Any],
        *,
        expected_revision: int,
        actor: str,
        tenant_id: str,
    ) -> dict[str, Any]:
        normalized = str(route_key or "").strip()
        current_entry = self._find_entry(normalized)
        if current_entry is None:
            raise NotFoundError("model registry entry not found", details={"route_key": normalized})
        previous_registry_version = self.registry_store.version
        row = self.registry_store.get_override(current_entry.route_key)
        current_revision = int(row.get("revision") or 0) if row is not None else 0
        if int(expected_revision) != current_revision:
            raise ConflictError(
                "model registry revision conflict",
                details={
                    "route_key": current_entry.route_key,
                    "expected_revision": int(expected_revision),
                    "current_revision": current_revision,
                },
            )
        body = dict(payload)
        body_route_key = str(body.get("route_key") or "").strip()
        if not body_route_key:
            body["route_key"] = current_entry.route_key
        elif body_route_key.casefold() != current_entry.route_key.casefold():
            raise ValidationError(
                "route_key in the request body does not match the path",
                details={
                    "valid": False,
                    "mode": "update",
                    "errors": [
                        _issue("route_key", "route_key must match the path parameter", "route_key_mismatch")
                    ],
                    "error_count": 1,
                },
            )
        if "status" not in body:
            body["status"] = current_entry.status
        entry = self._validate(body, mode="update")
        if row is None:
            stored = self._insert_override(
                entry, actor=actor, route_key=entry.route_key
            )
        else:
            stored = self.registry_store.update_override(
                current_entry.route_key,
                entry,
                expected_revision=int(expected_revision),
                actor=actor,
            )
        self.registry_store.reload(record_change=False)
        self._sync_provider_adapters()
        revision = int(stored.get("revision") or 0)
        self.registry_store.record_admin_change(
            entry.route_key,
            "updated",
            actor=actor,
            previous_entry=current_entry,
            detail={
                "override_revision": revision,
                "previous_override_revision": current_revision,
                "previous_registry_version": previous_registry_version,
                "status": entry.status,
            },
        )
        self._audit(
            "admin.model_registry.updated",
            route_key=entry.route_key,
            revision=revision,
            actor=actor,
            tenant_id=tenant_id,
            detail={"previous_revision": current_revision, "status": entry.status},
        )
        return self.get_entry(entry.route_key)

    def set_status(
        self,
        route_key: str,
        status: str,
        *,
        expected_revision: int | None = None,
        actor: str,
        tenant_id: str,
    ) -> dict[str, Any]:
        normalized_status = str(status or "").strip().casefold()
        if normalized_status not in _STATUSES:
            raise ValidationError(
                "status must be active or disabled",
                details={
                    "valid": False,
                    "mode": "status",
                    "errors": [_issue("status", "status must be active or disabled", "invalid_status")],
                    "error_count": 1,
                },
            )
        entry = self._find_entry(route_key)
        if entry is None:
            raise NotFoundError("model registry entry not found", details={"route_key": route_key})
        previous_registry_version = self.registry_store.version
        row = self.registry_store.get_override(entry.route_key)
        current_revision = int(row.get("revision") or 0) if row is not None else 0
        if expected_revision is not None and int(expected_revision) != current_revision:
            raise ConflictError(
                "model registry revision conflict",
                details={
                    "route_key": entry.route_key,
                    "expected_revision": int(expected_revision),
                    "current_revision": current_revision,
                },
            )
        body = entry.model_dump(mode="json", by_alias=True)
        body["status"] = normalized_status
        updated_entry = self._validate(body, mode="update")
        if row is None:
            stored = self._insert_override(
                updated_entry, actor=actor, route_key=updated_entry.route_key
            )
        else:
            stored = self.registry_store.update_override(
                entry.route_key,
                updated_entry,
                expected_revision=current_revision,
                actor=actor,
            )
        self.registry_store.reload(record_change=False)
        self._sync_provider_adapters()
        revision = int(stored.get("revision") or 0)
        self.registry_store.record_admin_change(
            entry.route_key,
            "status_changed",
            actor=actor,
            previous_entry=entry,
            detail={
                "override_revision": revision,
                "previous_override_revision": current_revision,
                "previous_registry_version": previous_registry_version,
                "previous_status": entry.status,
                "status": normalized_status,
            },
        )
        self._audit(
            "admin.model_registry.status_changed",
            route_key=entry.route_key,
            revision=revision,
            actor=actor,
            tenant_id=tenant_id,
            detail={"status": normalized_status, "previous_revision": current_revision},
        )
        return self.get_entry(entry.route_key)

    def reload(self, *, actor: str, tenant_id: str) -> dict[str, Any]:
        registry = self.registry_store.reload(actor=actor, source="admin")
        self._sync_provider_adapters()
        overrides = self.registry_store.overrides()
        payload = {
            "reloaded": True,
            "registry_version": registry.version,
            "base_count": len(self.registry_store.base_snapshot.models),
            "override_count": len(overrides),
            "effective_count": len(registry.models),
            "source": registry.source,
            "degraded": bool(registry.degraded),
            "refreshed_at": iso_now(),
        }
        self._audit(
            "admin.model_registry.reloaded",
            route_key="*",
            revision=0,
            actor=actor,
            tenant_id=tenant_id,
            detail={
                "base_count": payload["base_count"],
                "override_count": payload["override_count"],
                "effective_count": payload["effective_count"],
            },
        )
        return payload

    def delete_entry(
        self,
        route_key: str,
        *,
        expected_revision: int,
        actor: str,
        tenant_id: str,
    ) -> dict[str, Any]:
        entry = self._find_entry(route_key)
        if entry is None:
            raise NotFoundError(
                "model registry entry not found", details={"route_key": route_key}
            )
        previous_registry_version = self.registry_store.version
        row = self.registry_store.get_override(entry.route_key)
        if row is None:
            raise GatewayError(
                "model registry baseline entries cannot be deleted",
                code="baseline_not_deletable",
                status_code=409,
                details={"route_key": entry.route_key, "source": "config"},
            )
        current_revision = int(row.get("revision") or 0)
        if int(expected_revision) != current_revision:
            raise ConflictError(
                "model registry revision conflict",
                details={
                    "route_key": entry.route_key,
                    "expected_revision": int(expected_revision),
                    "current_revision": current_revision,
                },
            )
        try:
            deleted_row = self.registry_store.delete_override(
                entry.route_key, expected_revision=int(expected_revision)
            )
        except LookupError:
            raise NotFoundError(
                "model registry entry not found", details={"route_key": route_key}
            ) from None
        self.registry_store.reload(record_change=False)
        self._sync_provider_adapters()
        reverted_to = (
            "config"
            if self.registry_store.base_entry(entry.route_key) is not None
            else "removed"
        )
        previous_revision = int(deleted_row.get("revision") or current_revision)
        self.registry_store.record_admin_change(
            entry.route_key,
            "deleted",
            actor=actor,
            previous_entry=entry,
            detail={
                "override_revision": previous_revision,
                "previous_registry_version": previous_registry_version,
                "reverted_to": reverted_to,
            },
        )
        self._audit(
            "admin.model_registry.deleted",
            route_key=entry.route_key,
            revision=previous_revision,
            actor=actor,
            tenant_id=tenant_id,
            detail={
                "previous_revision": previous_revision,
                "reverted_to": reverted_to,
            },
        )
        return {
            "deleted": True,
            "route_key": entry.route_key,
            "previous_revision": previous_revision,
            "reverted_to": reverted_to,
        }

    @staticmethod
    def _audit_time_filter(value: str | None, field: str) -> str | None:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationError(
                "invalid audit time filter",
                details={
                    "valid": False,
                    "mode": "audit",
                    "errors": [
                        _issue(
                            field,
                            "must be an ISO-8601 timestamp",
                            "invalid_datetime",
                        )
                    ],
                    "error_count": 1,
                },
            ) from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat(timespec="milliseconds")

    def list_audit_entries(
        self,
        *,
        tenant_id: str,
        route_key: str | None = None,
        action: str | None = None,
        user_id: str | None = None,
        actor: str | None = None,
        created_from: str | None = None,
        created_to: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        actor_filter = str(actor or "").strip()
        user_filter = str(user_id or "").strip()
        actor_conflict = bool(
            actor_filter and user_filter and actor_filter != user_filter
        )
        conditions = [
            "tenant_id = ?",
            "resource_type = 'model_registry'",
        ]
        params: list[Any] = [str(tenant_id or "")]
        route_filter = str(route_key or "").strip()
        if route_filter:
            conditions.append("LOWER(resource_id) = LOWER(?)")
            params.append(route_filter)
        action_filter = str(action or "").strip()
        if action_filter:
            conditions.append("action = ?")
            params.append(action_filter)
        user_filter_value = user_filter or actor_filter
        if actor_conflict:
            conditions.append("1 = 0")
        elif user_filter_value:
            conditions.append("user_id = ?")
            params.append(user_filter_value)
        from_bound = self._audit_time_filter(created_from, "created_from")
        if from_bound is not None:
            conditions.append("created_at >= ?")
            params.append(from_bound)
        to_bound = self._audit_time_filter(created_to, "created_to")
        if to_bound is not None:
            conditions.append("created_at <= ?")
            params.append(to_bound)
        where = " AND ".join(conditions)
        total_row = self.db.fetchone(
            f"SELECT COUNT(*) AS count FROM audit_log WHERE {where}", params
        )
        total = int((total_row or {}).get("count") or 0)
        safe_page = max(1, int(page or 1))
        safe_size = max(1, min(200, int(page_size or 20)))
        offset = (safe_page - 1) * safe_size
        rows = self.db.fetchall(
            f"""
            SELECT id, created_at, user_id, action, resource_id, detail_json
              FROM audit_log
             WHERE {where}
             ORDER BY created_at DESC, id DESC
             LIMIT ? OFFSET ?
            """,
            [*params, safe_size, offset],
        )
        items: list[dict[str, Any]] = []
        for row in rows:
            try:
                parsed = json.loads(row.get("detail_json") or "{}")
            except (TypeError, ValueError):
                parsed = {}
            detail = redact_mapping(parsed) if isinstance(parsed, dict) else {}
            revision_value = detail.get("revision")
            try:
                revision = (
                    int(revision_value) if revision_value is not None else None
                )
            except (TypeError, ValueError):
                revision = None
            items.append(
                {
                    "id": row.get("id"),
                    "created_at": row.get("created_at"),
                    "actor": row.get("user_id"),
                    "action": row.get("action"),
                    "route_key": row.get("resource_id"),
                    "revision": revision,
                    "detail": detail,
                }
            )
        return {
            "items": items,
            "total": total,
            "page": safe_page,
            "page_size": safe_size,
            "count": len(items),
        }


__all__ = ["ModelRegistryAdminService"]
