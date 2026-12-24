from __future__ import annotations

import hashlib
import json
import sqlite3
from copy import deepcopy
from pathlib import Path
from typing import Any, Iterable, Mapping

from pydantic import BaseModel, ConfigDict, Field

from app.domain.ids import iso_now, new_id
from app.capabilities.generation.prompt.parser import PromptSchema
from app.domain.ports import DatabasePort


def _is_missing_table_error(exc: BaseException) -> bool:
    message = str(exc).casefold()
    if isinstance(exc, sqlite3.OperationalError) and "no such table" in message:
        return True
    if getattr(exc, "sqlstate", None) == "42P01":
        return True
    return "does not exist" in message and "relation" in message


DEFAULT_PRODUCT = "seedance_mock"
HARNESS_STATUSES: tuple[str, ...] = ("active", "canary", "deprecated", "disabled")
HARNESS_SCOPE_TYPES: tuple[str, ...] = ("global", "tenant", "user", "ratio")


def stable_bucket(
    tenant_id: str | None, user_id: str | None, product: str, version: str
) -> float:
    """Deterministic [0, 1) bucket for canary/ratio rollout selection."""

    material = f"{tenant_id or ''}:{user_id or ''}:{product}:{version}"
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) / float(0xFFFFFFFF)


class HarnessProfile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = ""
    tenant_id: str | None = None
    product: str
    version: str
    harness_version: str = ""
    model_name: str | None = None
    model_version: str
    provider: str = "mock"
    capabilities: dict[str, Any] = Field(default_factory=dict)
    prompt_template: str
    param_mapping: dict[str, Any] = Field(default_factory=dict)
    negative_constraints: list[str] = Field(default_factory=list)
    sync_rules: dict[str, Any] = Field(default_factory=dict)
    retry_policy: dict[str, Any] = Field(default_factory=dict)
    status: str = "active"
    scope_type: str = "global"
    user_id: str | None = None
    rollout_ratio: float = 1.0
    is_active: bool = True
    created_at: str = ""

    def model_post_init(self, __context: Any) -> None:
        if not self.harness_version:
            self.harness_version = self.version
        if not self.model_name:
            self.model_name = self.model_version
        try:
            self.rollout_ratio = max(0.0, min(1.0, float(self.rollout_ratio)))
        except (TypeError, ValueError):
            self.rollout_ratio = 1.0
        if self.status not in HARNESS_STATUSES:
            self.status = "disabled"
        if self.scope_type not in HARNESS_SCOPE_TYPES:
            self.scope_type = "global"

    @classmethod
    def from_db_row(cls, row: Mapping[str, Any]) -> HarnessProfile:
        data = dict(row)
        json_fields = {
            "capabilities": "capabilities_json",
            "param_mapping": "param_mapping_json",
            "negative_constraints": "negative_constraints_json",
            "sync_rules": "sync_rules_json",
            "retry_policy": "retry_policy_json",
        }
        for field_name, column_name in json_fields.items():
            raw = data.get(column_name, data.get(field_name))
            if isinstance(raw, str):
                parsed = json.loads(raw) if raw.strip() else None
            else:
                parsed = raw
            if field_name in {"capabilities", "param_mapping", "sync_rules", "retry_policy"}:
                data[field_name] = parsed if isinstance(parsed, dict) else {}
            else:
                data[field_name] = parsed if isinstance(parsed, list) else []
        if "is_active" in data:
            active_value = data["is_active"]
            if isinstance(active_value, str):
                data["is_active"] = active_value.strip().casefold() in {
                    "1",
                    "true",
                    "yes",
                    "on",
                }
            else:
                data["is_active"] = bool(active_value)
        raw_status = str(data.get("status") or "").strip().casefold()
        if not raw_status:
            data["status"] = "active" if data.get("is_active", True) else "disabled"
        elif data.get("is_active") is False and raw_status == "active":
            # Legacy rows only knew is_active; a false flag means disabled.
            data["status"] = "disabled"
        data["is_active"] = str(data.get("status") or "active").casefold() == "active"
        data.setdefault("harness_version", data.get("version"))
        if not data.get("model_name"):
            data["model_name"] = data.get("model_version")
        try:
            data["rollout_ratio"] = max(
                0.0, min(1.0, float(data.get("rollout_ratio", 1.0)))
            )
        except (TypeError, ValueError):
            data["rollout_ratio"] = 1.0
        data.setdefault("scope_type", "global")
        data.pop("prompt_template_json", None)
        return cls.model_validate(data)


class HarnessResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    profile: HarnessProfile
    rendered_prompt: str
    # Exact prompt sent to the vendor. When prompt enhancement is disabled this
    # is the user's raw prompt; rendered_prompt stays internal metadata/audit.
    vendor_prompt: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class HarnessSelection(BaseModel):
    model_config = ConfigDict(extra="allow")

    profile: HarnessProfile
    reason: str = "active"
    degraded: bool = False
    degradation_reason: str | None = None
    bucket: float | None = None
    requested_version: str | None = None
    candidates_considered: int = 0
    source: str = "database"

    def summary(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile.id,
            "product": self.profile.product,
            "harness_version": self.profile.version,
            "status": self.profile.status,
            "model_name": self.profile.model_name,
            "model_version": self.profile.model_version,
            "provider": self.profile.provider,
            "scope_type": self.profile.scope_type,
            "tenant_id": self.profile.tenant_id,
            "user_id": self.profile.user_id,
            "rollout_ratio": self.profile.rollout_ratio,
            "reason": self.reason,
            "degraded": bool(self.degraded),
            "degradation_reason": self.degradation_reason,
            "bucket": self.bucket,
            "requested_version": self.requested_version,
            "candidates_considered": self.candidates_considered,
            "source": self.source,
        }


_BUILTIN_PROMPT_TEMPLATE = (
    "Seedance mock harness {harness_version}\n"
    "Render a {duration_ms} ms video at {aspect_ratio}, {resolution}.\n"
    "Subject: {subject}\nScene: {scene}\nAction: {action}\nCamera: {camera}\n"
    "Visual style: {style}\nLighting: {lighting}\nAudio: {audio}\n"
    "Subtitles: {subtitles}\nReferences: {references}\n"
    "Negative constraints (must avoid): {negative_constraints}\n"
    "Sync rules: {sync_rules}\n"
    "Keep the subject identity, spatial relationships, motion continuity, "
    "audio timing, and subtitle timing consistent across the entire shot."
)


def _builtin_profile(product: str) -> HarnessProfile:
    return HarnessProfile(
        id=new_id("harness"),
        tenant_id=None,
        product=product,
        version="builtin-v1",
        harness_version="builtin-v1",
        model_name="seedance-mock-v1",
        model_version="seedance-mock-v1",
        provider="mock",
        capabilities={
            "min_duration_ms": 1000,
            "max_duration_ms": 10000,
            "resolutions": ["720p", "1080p"],
            "default_resolution": "1080p",
            "aspect_ratios": ["16:9", "9:16", "1:1", "4:3"],
            "supports_audio": True,
            "supports_subtitles": True,
            "max_references": 8,
        },
        prompt_template=_BUILTIN_PROMPT_TEMPLATE,
        param_mapping={
            "duration_ms": "duration_ms",
            "aspect_ratio": "aspect_ratio",
            "resolution": "resolution",
            "audio": "audio",
            "subtitles": "subtitles",
            "negative_constraints": "negative_constraints",
            "sync_rules": "sync_rules",
            "references": "references",
        },
        negative_constraints=[
            "违和感",
            "错位",
            "音画不同步",
            "穿模",
            "闪烁",
            "多余肢体",
            "字幕乱码",
        ],
        sync_rules={
            "audio_video_sync": True,
            "audio_subtitle_sync": True,
            "lip_sync": True,
            "require_audio_track": True,
            "subtitle_timing_source": "audio",
            "max_av_offset_ms": 80,
            "max_subtitle_offset_ms": 120,
        },
        retry_policy={"max_attempts": 2, "backoff_ms": 500},
        status="active",
        scope_type="global",
        rollout_ratio=1.0,
        is_active=True,
        created_at=iso_now(),
    )


class HarnessEngine:
    """Loads active product harness profiles and renders provider-ready prompts."""

    def __init__(
        self,
        db: DatabasePort,
        harness_dir: Path,
        *,
        grayscale_enabled: bool = False,
    ) -> None:
        self.db = db
        self.harness_dir = Path(harness_dir)
        self.grayscale_enabled = bool(grayscale_enabled)

    def bootstrap_configured_profiles(self) -> list[str]:
        """Seed product/version rows from bundled JSON when they do not exist yet.

        Existing database rows (including admin edits, disabled or scoped
        variants) are never overwritten by startup bootstrap.
        """

        seeded: list[str] = []
        seen: set[tuple[str, str]] = set()
        paths = sorted(self.harness_dir.glob("harness.*.json")) + sorted(
            self.harness_dir.glob("*.json")
        )
        for config_path in paths:
            if not config_path.is_file():
                continue
            try:
                raw_config = json.loads(config_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for profile_data in self._profile_config_entries(raw_config):
                product = str(profile_data.get("product") or "").strip()
                version = str(profile_data.get("version") or "v1").strip() or "v1"
                if not product or product == DEFAULT_PRODUCT or (product, version) in seen:
                    continue
                seen.add((product, version))
                if self._fetch_profile_version(product, version) is not None:
                    continue
                profile = self._build_config_profile(profile_data, config_path, product)
                self._upsert_profile(profile)
                seeded.append(product)
        return seeded

    def load_profile(self, product: str = DEFAULT_PRODUCT) -> HarnessProfile:
        product = (product or DEFAULT_PRODUCT).strip() or DEFAULT_PRODUCT
        row = self._fetch_active_profile(product)
        if row:
            return HarnessProfile.from_db_row(row)

        profile = self._profile_from_config(product)
        if profile is None:
            raise FileNotFoundError(
                f"no active harness profile or seed config found for product {product!r} in {self.harness_dir}"
            )

        self._upsert_profile(profile)
        persisted = self._fetch_profile_version(profile.product, profile.version)
        return HarnessProfile.from_db_row(persisted) if persisted else profile

    def save_profile(self, profile: HarnessProfile) -> HarnessProfile:
        """Insert or update a version row (used by the V3-2 admin service)."""

        self._upsert_profile(profile)
        persisted = self._fetch_profile_version(profile.product, profile.version)
        return (
            HarnessProfile.from_db_row(persisted) if persisted else profile
        )

    def select(
        self,
        product: str = DEFAULT_PRODUCT,
        *,
        tenant_id: str | None = None,
        user_id: str | None = None,
        override_version: str | None = None,
        override_profile_id: str | None = None,
        grayscale_enabled: bool | None = None,
    ) -> HarnessSelection:
        """Select active/canary/override version deterministically, fallback builtin."""

        product = (product or DEFAULT_PRODUCT).strip() or DEFAULT_PRODUCT
        rows = self._fetch_profiles(product)
        if not rows:
            # Lazy bootstrap for deployments that did not restart after a new
            # bundled harness profile was added. Only an actually missing
            # product is seeded; explicitly disabled DB rows stay disabled.
            configured = self._profile_from_config(product)
            if configured is not None:
                self._upsert_profile(configured)
                rows = self._fetch_profiles(product)
        degraded = False
        degradation_reason: str | None = None
        requested = override_version or override_profile_id
        if requested:
            for row in rows:
                matched = (
                    override_profile_id
                    and row.get("id") == override_profile_id
                ) or (
                    override_version
                    and str(row.get("version") or "") == str(override_version)
                )
                if not matched:
                    continue
                row_status = str(row.get("status") or "").strip().casefold()
                if not row_status:
                    row_status = (
                        "active" if row.get("is_active", 1) else "disabled"
                    )
                if row_status == "disabled":
                    break
                return HarnessSelection(
                    profile=HarnessProfile.from_db_row(row),
                    reason="override",
                    requested_version=str(override_version or row.get("version")),
                    candidates_considered=len(rows),
                    source="database",
                )
            degraded = True
            degradation_reason = f"harness_override_unavailable:{requested}"

        gray = (
            self.grayscale_enabled
            if grayscale_enabled is None
            else bool(grayscale_enabled)
        )
        active_candidates: list[tuple[int, str, dict[str, Any], float | None, str]] = []
        canary_candidates: list[tuple[int, str, dict[str, Any], float | None, str]] = []
        for row in rows:
            if not self._scope_matches(row, tenant_id, user_id):
                continue
            status = str(row.get("status") or "").strip().casefold()
            if not status:
                status = "active" if row.get("is_active", 1) else "disabled"
            if status not in {"active", "canary"}:
                continue
            scope_type = str(row.get("scope_type") or "global").strip().casefold()
            try:
                ratio = max(
                    0.0, min(1.0, float(row.get("rollout_ratio", 1.0)))
                )
            except (TypeError, ValueError):
                ratio = 1.0
            bucket = stable_bucket(
                tenant_id, user_id, product, str(row.get("version") or "")
            )
            specificity = (
                (3 if row.get("user_id") else 0)
                + (2 if row.get("tenant_id") else 0)
                + (
                    1
                    if not row.get("tenant_id") and not row.get("user_id")
                    else 0
                )
            )
            created = str(row.get("created_at") or "")
            if status == "canary":
                if gray and bucket < ratio:
                    canary_candidates.append(
                        (specificity, created, row, bucket, "canary")
                    )
                continue
            if scope_type == "ratio":
                if bucket < ratio:
                    active_candidates.append(
                        (specificity, created, row, bucket, "active_ratio")
                    )
                continue
            active_candidates.append(
                (specificity, created, row, None, "active")
            )

        def _pick(
            items: list[tuple[int, str, dict[str, Any], float | None, str]]
        ) -> tuple[int, str, dict[str, Any], float | None, str] | None:
            if not items:
                return None
            return max(
                items,
                key=lambda item: (
                    item[0],
                    item[1],
                    str(item[2].get("version") or ""),
                    str(item[2].get("id") or ""),
                ),
            )

        active = _pick(active_candidates)
        canary = _pick(canary_candidates)
        chosen: tuple[int, str, dict[str, Any], float | None, str] | None = None
        if canary is not None and (active is None or canary[0] >= active[0]):
            chosen = canary
        elif active is not None:
            chosen = active
        if chosen is not None:
            return HarnessSelection(
                profile=HarnessProfile.from_db_row(chosen[2]),
                reason=chosen[4],
                degraded=degraded,
                degradation_reason=degradation_reason,
                bucket=chosen[3],
                requested_version=override_version,
                candidates_considered=len(rows),
                source="database",
            )

        degraded = True
        if degradation_reason is None:
            degradation_reason = "no_available_harness_profile"
        fallback_profile, source = self._fallback_profile(product)
        return HarnessSelection(
            profile=fallback_profile,
            reason="fallback_default",
            degraded=True,
            degradation_reason=degradation_reason,
            candidates_considered=len(rows),
            source=source,
        )

    def _profile_from_config(self, product: str) -> HarnessProfile | None:
        product = (product or DEFAULT_PRODUCT).strip() or DEFAULT_PRODUCT
        direct_path = self.harness_dir / f"{product}.json"
        candidates = [direct_path]
        if product == DEFAULT_PRODUCT:
            candidates.append(self.harness_dir / "seedance_mock.json")
        candidates.extend(sorted(self.harness_dir.glob("harness.*.json")))
        candidates.extend(sorted(self.harness_dir.glob("*.json")))
        seen: set[Path] = set()
        for config_path in candidates:
            if config_path in seen or not config_path.is_file():
                continue
            seen.add(config_path)
            raw_config = json.loads(config_path.read_text(encoding="utf-8"))
            for profile_data in self._profile_config_entries(raw_config):
                candidate_product = str(profile_data.get("product") or "").strip()
                direct = config_path == direct_path
                if direct and candidate_product and candidate_product != product:
                    continue
                if not direct and candidate_product != product:
                    continue
                return self._build_config_profile(profile_data, config_path, product)
        return None

    @staticmethod
    def _profile_config_entries(raw_config: Any) -> list[dict[str, Any]]:
        if isinstance(raw_config, list):
            return [item for item in raw_config if isinstance(item, dict)]
        if not isinstance(raw_config, dict):
            return []
        profiles = raw_config.get("profiles")
        if isinstance(profiles, list):
            return [item for item in profiles if isinstance(item, dict)]
        profile = raw_config.get("profile")
        if isinstance(profile, dict):
            return [profile]
        return [raw_config]

    @staticmethod
    def _build_config_profile(
        profile_data: dict[str, Any], config_path: Path, product: str
    ) -> HarnessProfile:
        profile_data = dict(profile_data)
        profile_data.setdefault("product", product)
        profile_data.setdefault("provider", "mock")
        profile_data.setdefault("status", "active")
        profile_data.setdefault("is_active", profile_data.get("status") == "active")
        profile_data.setdefault("id", new_id("harness"))
        profile_data.setdefault("created_at", iso_now())
        profile = HarnessProfile.model_validate(profile_data)
        if not profile.id:
            profile = profile.model_copy(update={"id": new_id("harness")})
        if not profile.created_at:
            profile = profile.model_copy(update={"created_at": iso_now()})
        return profile.model_copy(update={"is_active": profile.status == "active"})

    def _fallback_profile(self, product: str) -> tuple[HarnessProfile, str]:
        try:
            config_profile = self._profile_from_config(product)
        except Exception:
            config_profile = None
        if config_profile is not None:
            return config_profile, "config_fallback"
        return _builtin_profile(product), "builtin"

    def _fetch_profiles(self, product: str) -> list[dict[str, Any]]:
        sql = """
            SELECT * FROM product_harness_profile
            WHERE product = ?
            ORDER BY created_at DESC, rowid DESC
        """
        try:
            return self.db.fetchall(sql, (product,))
        except Exception as exc:
            if not _is_missing_table_error(exc):
                raise
            self.db.init_schema()
            return self.db.fetchall(sql, (product,))

    @staticmethod
    def _scope_matches(
        row: Mapping[str, Any], tenant_id: str | None, user_id: str | None
    ) -> bool:
        row_tenant = row.get("tenant_id")
        row_user = row.get("user_id")
        if row_tenant and row_tenant != tenant_id:
            return False
        if row_user and row_user != user_id:
            return False
        scope = str(row.get("scope_type") or "global").strip().casefold()
        if scope == "tenant" and (not row_tenant or row_tenant != tenant_id):
            return False
        if scope == "user" and (not row_user or row_user != user_id):
            return False
        return True

    def render(
        self,
        schema: PromptSchema,
        profile: HarnessProfile,
        *,
        include_memory_references: bool = True,
    ) -> HarnessResult:
        merged_constraints = self._merge_unique(
            profile.negative_constraints,
            schema.negative_constraints,
        )
        requested_resolution = getattr(schema, "resolution", None)
        resolution = (
            str(requested_resolution).strip()
            if isinstance(requested_resolution, str) and requested_resolution.strip()
            else self._select_resolution(profile)
        )
        render_schema = schema
        if not include_memory_references:
            material_refs = [
                reference
                for reference in schema.references
                if not (
                    isinstance(reference, dict)
                    and str(
                        reference.get("type") or reference.get("kind") or ""
                    ).strip().casefold()
                    == "memory"
                )
            ]
            if len(material_refs) != len(schema.references):
                render_schema = schema.model_copy(
                    update={"references": material_refs}
                )
        schema_context = render_schema.model_dump()
        raw_prompt = schema_context.pop("raw_prompt", "")

        context: dict[str, Any] = {
            **schema_context,
            "raw_prompt": raw_prompt,
            "duration_ms": schema.duration_ms,
            "aspect_ratio": schema.aspect_ratio,
            "resolution": resolution,
            "negative_constraints": merged_constraints,
            "sync_rules": deepcopy(profile.sync_rules),
            "harness_version": profile.version,
            "model_version": profile.model_version,
            "provider": profile.provider,
            "product": profile.product,
        }
        rendered_prompt = self._render_template(profile.prompt_template, context)

        canonical_params: dict[str, Any] = {
            "duration_ms": schema.duration_ms,
            "aspect_ratio": schema.aspect_ratio,
            "resolution": resolution,
            "audio": deepcopy(schema.audio),
            "subtitles": deepcopy(schema.subtitles),
            "negative_constraints": deepcopy(merged_constraints),
            "sync_rules": deepcopy(profile.sync_rules),
            "harness_version": profile.version,
            "model_version": profile.model_version,
        }
        params = deepcopy(canonical_params)
        self._apply_param_mapping(params, context, profile.param_mapping)
        for key, value in canonical_params.items():
            params[key] = deepcopy(value)

        metadata: dict[str, Any] = {
            "harness_profile_id": profile.id,
            "product": profile.product,
            "harness_version": profile.version,
            "harness_status": profile.status,
            "model_name": profile.model_name,
            "model_version": profile.model_version,
            "provider": profile.provider,
            "resolution": resolution,
            "negative_constraint_count": len(merged_constraints),
            "reference_count": len(schema.references),
            "memory_ref_count": len(schema.memory_refs),
            "enhanced": schema.enhanced,
        }
        return HarnessResult(
            profile=profile,
            rendered_prompt=rendered_prompt,
            params=params,
            metadata=metadata,
        )

    def _fetch_active_profile(self, product: str) -> dict[str, Any] | None:
        sql = """
            SELECT * FROM product_harness_profile
            WHERE product = ? AND is_active = 1 AND status = 'active'
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
        """
        try:
            return self.db.fetchone(sql, (product,))
        except Exception as exc:
            if not _is_missing_table_error(exc):
                raise
            self.db.init_schema()
            return self.db.fetchone(sql, (product,))

    def _fetch_profile_version(self, product: str, version: str) -> dict[str, Any] | None:
        return self.db.fetchone(
            """
            SELECT * FROM product_harness_profile
            WHERE product = ? AND version = ?
            LIMIT 1
            """,
            (product, version),
        )

    def _upsert_profile(self, profile: HarnessProfile) -> None:
        sql = """
            INSERT INTO product_harness_profile
              (id, tenant_id, user_id, product, version, model_name,
               model_version, provider, status, scope_type, rollout_ratio,
               capabilities_json, prompt_template, param_mapping_json,
               negative_constraints_json, sync_rules_json, retry_policy_json,
               is_active, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(product, version) DO UPDATE SET
              tenant_id = excluded.tenant_id,
              user_id = excluded.user_id,
              model_name = excluded.model_name,
              model_version = excluded.model_version,
              provider = excluded.provider,
              status = excluded.status,
              scope_type = excluded.scope_type,
              rollout_ratio = excluded.rollout_ratio,
              capabilities_json = excluded.capabilities_json,
              prompt_template = excluded.prompt_template,
              param_mapping_json = excluded.param_mapping_json,
              negative_constraints_json = excluded.negative_constraints_json,
              sync_rules_json = excluded.sync_rules_json,
              retry_policy_json = excluded.retry_policy_json,
              is_active = excluded.is_active
        """
        values = (
            profile.id,
            profile.tenant_id,
            profile.user_id,
            profile.product,
            profile.version,
            profile.model_name or profile.model_version,
            profile.model_version,
            profile.provider,
            profile.status,
            profile.scope_type,
            float(profile.rollout_ratio),
            json.dumps(profile.capabilities, ensure_ascii=False, default=str),
            profile.prompt_template,
            json.dumps(profile.param_mapping, ensure_ascii=False, default=str),
            json.dumps(profile.negative_constraints, ensure_ascii=False, default=str),
            json.dumps(profile.sync_rules, ensure_ascii=False, default=str),
            json.dumps(profile.retry_policy, ensure_ascii=False, default=str),
            1 if profile.is_active else 0,
            profile.created_at,
        )
        try:
            self.db.execute(sql, values)
        except Exception as exc:
            if not _is_missing_table_error(exc):
                raise
            self.db.init_schema()
            self.db.execute(sql, values)

    @staticmethod
    def _merge_unique(*groups: Iterable[str]) -> list[str]:
        merged: list[str] = []
        seen: set[str] = set()
        for group in groups:
            for value in group:
                text = str(value).strip()
                if not text:
                    continue
                key = text.casefold()
                if key in seen:
                    continue
                seen.add(key)
                merged.append(text)
        return merged

    @staticmethod
    def _select_resolution(profile: HarnessProfile) -> str:
        capabilities = profile.capabilities
        default_resolution = capabilities.get("default_resolution")
        if isinstance(default_resolution, str) and default_resolution.strip():
            return default_resolution.strip()

        resolutions = capabilities.get("resolutions")
        names: list[str] = []
        if isinstance(resolutions, list):
            for item in resolutions:
                if isinstance(item, str):
                    names.append(item)
                elif isinstance(item, dict):
                    value = (
                        item.get("name")
                        or item.get("resolution")
                        or item.get("value")
                        or item.get("label")
                    )
                    if isinstance(value, str):
                        names.append(value)
        elif isinstance(resolutions, dict):
            names.extend(
                str(name) for name, enabled in resolutions.items() if enabled
            )
        if "1080p" in names:
            return "1080p"
        if names:
            return names[0]
        return "1080p"

    @classmethod
    def _render_template(cls, template: str, context: dict[str, Any]) -> str:
        values = {key: cls._template_value(key, value) for key, value in context.items()}

        class SafeValues(dict[str, str]):
            def __missing__(self, key: str) -> str:
                return ""

        try:
            return template.format_map(SafeValues(values)).strip()
        except (KeyError, ValueError) as exc:
            raise ValueError("invalid harness prompt_template") from exc

    @staticmethod
    def _template_value(key: str, value: Any) -> str:
        if value is None:
            return ""
        if key == "negative_constraints" and isinstance(value, list):
            return "、".join(str(item) for item in value)
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, default=str)
        return str(value)

    @staticmethod
    def _apply_param_mapping(
        params: dict[str, Any],
        context: dict[str, Any],
        mapping: Any,
    ) -> None:
        if isinstance(mapping, dict):
            entries: list[tuple[str, Any]] = list(mapping.items())
        elif isinstance(mapping, list):
            entries = []
            for item in mapping:
                if isinstance(item, dict):
                    source = item.get("source")
                    target = item.get("target", source)
                    entries.append((str(source or target), target))
        else:
            return

        for source_name, spec in entries:
            if isinstance(spec, str):
                source = source_name
                target = spec
                if target.startswith("$"):
                    target = target[1:]
                if source in context:
                    selected = context[source]
                    params[target] = deepcopy(selected)
                elif target in context:
                    selected = context[target]
                    params[source] = deepcopy(selected)
                else:
                    continue
                continue

            if isinstance(spec, dict):
                source = str(spec.get("source") or source_name)
                target = str(spec.get("target") or source_name)
                if source in context:
                    params[target] = deepcopy(context[source])
                elif "default" in spec:
                    params[target] = deepcopy(spec["default"])
