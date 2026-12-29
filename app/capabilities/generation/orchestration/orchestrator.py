from __future__ import annotations

import json
import time
from typing import Any

from app.core.config.settings import Settings
from app.domain.errors import GatewayError, ProviderFailure, ValidationError
from app.domain.ids import new_id, sha256_text
from app.domain.ports import (
    AuditPort,
    DatabasePort,
    ProviderResolverPort,
    TaskRepositoryPort,
)
from app.capabilities.generation.orchestration.ingress import IngressGateway, RequestContext
from app.capabilities.generation.orchestration.pending_generation import GenerationPendingStore
from app.capabilities.generation.prompt.enhancer import PromptEnhancer
from app.capabilities.generation.prompt.harness import (
    HarnessEngine,
    HarnessProfile,
    HarnessResult,
    HarnessSelection,
)
from app.capabilities.generation.prompt.mapper import ProviderRequestMapper
from app.capabilities.generation.prompt.parser import PromptParser, PromptSchema
from app.capabilities.generation.prompt.validator import (
    PromptValidationError,
    PromptValidator,
    audio_track_capability_applies,
    material_references,
)
from app.capabilities.governance.compliance.guards import PromptInjectionGuard
from app.capabilities.media.quality.failure_modes import FailureModeLibrary
from app.capabilities.media.quality.gate import QualityGate
from app.domain.models.memory import MemoryRef
from app.domain.models.provider import ProviderRequest
from app.domain.models.quality import QualityResult
from app.capabilities.generation.response.postprocess import ResponsePostProcessor
from app.core.contracts import GenerationTaskRequest, MAX_RAW_PROMPT_CHARS
from app.capabilities.generation.routing.quota import estimate_tokens
from app.capabilities.generation.routing.pricing import compute_usage_cost
from app.domain.models.model_routing import (
    RoutingCandidate,
    RoutingContext,
    RoutingRequirements,
)
from app.core.observability.logging import log_event, set_trace_id


def _as_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if isinstance(value, dict):
        return value
    return dict(value)


def _requested_resolution(parameters: Any) -> str | None:
    """Resolve an explicitly requested resolution from the RightHand DTO.

    Precedence is top-level ``parameters.resolution`` first, then the
    ``options`` bag, then ``options.settings`` and finally top-level
    ``settings``. Each source is an independent fallback; an options dict
    must never hide a top-level resolution.
    """

    if not isinstance(parameters, dict):
        return None

    candidates: list[Any] = [parameters.get("resolution")]
    options = parameters.get("options")
    if isinstance(options, dict):
        candidates.append(options.get("resolution"))
        nested_settings = options.get("settings")
        if isinstance(nested_settings, dict):
            candidates.append(nested_settings.get("resolution"))
    settings = parameters.get("settings")
    if isinstance(settings, dict):
        candidates.append(settings.get("resolution"))
    nested_parameters = parameters.get("parameters")
    if isinstance(nested_parameters, dict):
        candidates.append(nested_parameters.get("resolution"))
        nested_options = nested_parameters.get("options")
        if isinstance(nested_options, dict):
            candidates.append(nested_options.get("resolution"))
    for value in candidates:
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return None


def _ensure_prompt_within_limit(
    prompt: str, limit: int, model: str | None
) -> None:
    """Raise a readable 422 when the raw prompt exceeds the model limit."""

    if len(prompt) <= limit:
        return
    raise ValidationError(
        "raw_prompt exceeds the selected model capability limit "
        f"({len(prompt)} > {limit} characters)",
        details={
            "field": "raw_prompt",
            "max_prompt_characters": limit,
            "actual_characters": len(prompt),
            "model": model,
        },
    )


class GenerationOrchestrator:
    """Synchronous V1 generation pipeline with configurable prompt policy."""

    def __init__(
        self,
        *,
        db: DatabasePort,
        settings: Settings,
        ingress: IngressGateway,
        audit: AuditPort,
        memory_service: Any,
        harness_engine: HarnessEngine,
        provider_registry: ProviderResolverPort,
        quality_gate: QualityGate,
        postprocessor: ResponsePostProcessor,
        task_repository: TaskRepositoryPort,
        metrics: Any | None = None,
        model_registry: Any | None = None,
        model_router: Any | None = None,
        circuit_breaker: Any | None = None,
        quota_service: Any | None = None,
        failure_mode_library: Any | None = None,
        shadow_eval_service: Any | None = None,
        input_guard: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.ingress = ingress
        self.audit = audit
        self.memory = memory_service
        self.harness = harness_engine
        self.providers = provider_registry
        self.quality = quality_gate
        self.postprocessor = postprocessor
        self.tasks = task_repository
        self.metrics = metrics
        self.model_registry = model_registry
        self.model_router = model_router
        self.circuit_breaker = circuit_breaker
        self.quota_service = quota_service
        self.failure_mode_library = (
            failure_mode_library or FailureModeLibrary.builtin()
        )
        self.shadow_eval_service = shadow_eval_service
        self.input_guard = input_guard or PromptInjectionGuard(settings)
        self.pending_store = GenerationPendingStore(db)
        self.parser = PromptParser()
        self.enhancer = PromptEnhancer()
        self.validator = PromptValidator()

    def _effective_model_entry(self, request: Any, profile: Any) -> Any:
        """Resolve the registry entry that will actually receive the request."""

        registry = self.model_registry
        if registry is None:
            return None
        route_key = str(getattr(request, "route_key", "") or "").strip()
        if route_key:
            active = [
                entry
                for entry in registry.by_route_key(route_key)
                if str(getattr(entry, "status", "") or "").strip().casefold()
                == "active"
            ]
            if active:
                return max(
                    active,
                    key=lambda item: int(getattr(item, "priority", 0) or 0),
                )
        model = str(getattr(request, "model", "") or "").strip()
        if model:
            provider = str(getattr(self.settings, "provider", "") or "").strip()
            if not provider or provider.casefold() == "mock":
                provider = str(getattr(profile, "provider", "") or "").strip()
            if provider and provider.casefold() != "mock":
                entry = registry.find_provider_model(provider, model)
                if entry is not None:
                    return entry
            for entry in registry.models:
                if entry.model_name.casefold() == model.casefold():
                    return entry
        return None

    def _effective_prompt_limit(
        self, request: Any, profile: Any
    ) -> tuple[int, str | None]:
        """Return the effective prompt limit and model name.

        The selected capability binding's ``maxPromptCharacters`` is the
        authoritative limit. Models without an explicit value keep the
        configured fallback so the old 20k guardrail does not silently
        disappear for text/legacy models.
        """

        entry = self._effective_model_entry(request, profile)
        if entry is None and (
            str(getattr(request, "route_key", "") or "").strip()
            or str(getattr(request, "model", "") or "").strip()
        ):
            # Let route/model resolution report its own explicit error instead
            # of masking it with the fallback prompt limit.
            return MAX_RAW_PROMPT_CHARS, None
        if entry is not None:
            definitions = [
                item for item in entry.capability_definitions if item.enabled
            ]
            requested_capability = str(
                getattr(request, "capability_code", "") or ""
            ).strip()
            definition = None
            if requested_capability:
                definition = next(
                    (
                        item
                        for item in definitions
                        if item.code == requested_capability
                    ),
                    None,
                )
                if definition is None:
                    # Unknown capability is reported by the provider boundary;
                    # do not mask it with a prompt-length fallback.
                    return MAX_RAW_PROMPT_CHARS, entry.model_name
            elif definitions:
                definition = next(
                    (item for item in definitions if item.default_capability),
                    definitions[0],
                )
            if definition is not None:
                bindings = [item for item in definition.bindings if item.enabled]
                requested_binding = str(
                    getattr(request, "binding_code", "") or ""
                ).strip()
                binding = None
                if requested_binding:
                    binding = next(
                        (item for item in bindings if item.code == requested_binding),
                        None,
                    )
                    if binding is None:
                        return MAX_RAW_PROMPT_CHARS, entry.model_name
                elif bindings:
                    binding = next(
                        (item for item in bindings if item.default_binding),
                        bindings[0],
                    )
                if binding is not None:
                    raw_limit = (binding.capability or {}).get(
                        "maxPromptCharacters"
                    )
                    if (
                        isinstance(raw_limit, (int, float))
                        and not isinstance(raw_limit, bool)
                        and raw_limit > 0
                    ):
                        return int(raw_limit), entry.model_name
        fallback = int(getattr(self.settings, "max_prompt_chars", 20_000) or 20_000)
        return fallback, entry.model_name if entry is not None else None

    def _select_vendor_prompt(
        self, request: Any, harness_result: Any
    ) -> str:
        """Return the exact prompt sent to the vendor.

        Fidelity is the default. Harness rendering only replaces the request
        when prompt enhancement is explicitly enabled by the operator.
        """

        raw_prompt = str(getattr(request, "raw_prompt", "") or "").strip()
        rendered = str(getattr(harness_result, "rendered_prompt", "") or "").strip()
        if not bool(getattr(self.settings, "prompt_enhancement_enabled", False)):
            return raw_prompt
        return rendered or raw_prompt

    def _bounded_vendor_prompt(
        self, request: Any, harness_result: Any, limit: int
    ) -> str:
        """Select the vendor prompt and keep an opt-in enhancement in bounds.

        A valid raw prompt must never be rejected because an optional harness
        expansion exceeded the model's character budget; fall back to the
        verbatim prompt and record why.
        """

        vendor_prompt = self._select_vendor_prompt(request, harness_result)
        if len(vendor_prompt) <= limit:
            return vendor_prompt
        harness_result.metadata["prompt_enhancement_discarded"] = (
            "max_prompt_characters"
        )
        return str(getattr(request, "raw_prompt", "") or "").strip()

    def _save_prompt_run(
        self,
        *,
        task_id: str,
        tenant_id: str,
        raw_prompt: str,
        parsed: Any,
        enhanced: Any,
        profile: Any,
        checks: dict[str, Any],
        selection: Any | None = None,
    ) -> str:
        prompt_run_id = new_id("prompt")
        selection_data = (
            selection.summary()
            if selection is not None and hasattr(selection, "summary")
            else _as_dict(selection)
        )
        self.db.execute(
            """
            INSERT INTO prompt_enhancement_run
              (id, task_id, tenant_id, raw_prompt, parsed_json, enhanced_json,
               harness_version, model_version, checks_json, harness_profile_id,
               harness_status, selection_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            """,
            (
                prompt_run_id,
                task_id,
                tenant_id,
                raw_prompt,
                json.dumps(_as_dict(parsed), ensure_ascii=False, default=str),
                json.dumps(_as_dict(enhanced), ensure_ascii=False, default=str),
                getattr(profile, "version", None),
                getattr(profile, "model_version", None),
                json.dumps(checks, ensure_ascii=False, default=str),
                getattr(profile, "id", None),
                getattr(profile, "status", None),
                json.dumps(selection_data, ensure_ascii=False, default=str),
            ),
        )
        return prompt_run_id

    def _save_generation_task(
        self,
        *,
        task_id: str,
        request: GenerationTaskRequest,
        enhanced: Any,
        memory_refs: list[Any],
        profile: Any,
        provider_response: Any,
        quality_result: Any,
        response: dict[str, Any],
    ) -> None:
        self.db.execute(
            """
            INSERT OR REPLACE INTO generation_task
              (task_id, tenant_id, user_id, project_id, canvas_id, raw_prompt,
               enhanced_prompt_json, memory_refs_json, harness_profile_id,
               harness_version, model_version, provider, quality_result_json,
               result_json, routing_json, quota_state_json,
               harness_selection_json, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            """,
            (
                task_id,
                request.tenant_id,
                request.user_id,
                request.project_id,
                request.canvas_id,
                request.raw_prompt,
                json.dumps(_as_dict(enhanced), ensure_ascii=False, default=str),
                json.dumps(
                    [_as_dict(ref) for ref in memory_refs],
                    ensure_ascii=False,
                    default=str,
                ),
                getattr(profile, "id", None),
                getattr(profile, "version", None),
                getattr(provider_response, "model_version", None),
                getattr(provider_response, "provider", None),
                json.dumps(_as_dict(quality_result), ensure_ascii=False, default=str),
                json.dumps(response, ensure_ascii=False, default=str),
                json.dumps(
                    response.get("routing") or {}, ensure_ascii=False, default=str
                ),
                json.dumps(
                    response.get("quota_state") or {},
                    ensure_ascii=False,
                    default=str,
                ),
                json.dumps(
                    response.get("harness_selection") or {},
                    ensure_ascii=False,
                    default=str,
                ),
                response["status"],
            ),
        )

    def _build_memory_text(
        self,
        *,
        request: GenerationTaskRequest,
        enhanced: Any,
        provider_response: Any,
        quality_result: Any,
    ) -> tuple[str, str]:
        schema = _as_dict(enhanced)
        if quality_result.decision == "fail":
            content = (
                f"生成失败记录：{schema.get('subject', request.raw_prompt[:60])}；"
                f"场景：{schema.get('scene', '')}；"
                f"失败模式：{','.join(quality_result.failure_modes)}；"
                f"重试建议：{quality_result.retry_action}"
            )
            return content, "negative_memory"
        content = (
            f"生成产物记录：{schema.get('subject', request.raw_prompt[:60])}；"
            f"场景：{schema.get('scene', '')}；风格：{schema.get('style', '')}；"
            f"质量分：{quality_result.quality_score}；"
            f"产物：{getattr(provider_response, 'artifact_uri', '')}"
        )
        return content, "artifact_memory"

    @staticmethod
    def _extract_harness_overrides(
        request: GenerationTaskRequest,
    ) -> tuple[str | None, str | None]:
        options = getattr(request, "options", None) or {}
        override_version = options.get("harness_version")
        override_profile_id = options.get("harness_profile_id")
        nested = options.get("harness")
        if isinstance(nested, dict):
            override_version = override_version or nested.get("version")
            override_profile_id = override_profile_id or nested.get("profile_id")
        elif isinstance(nested, str) and not override_version:
            override_version = nested
        if not override_version and isinstance(
            options.get("harness_override"), str
        ):
            override_version = options.get("harness_override")
        return (
            str(override_version) if override_version else None,
            str(override_profile_id) if override_profile_id else None,
        )

    @staticmethod
    def _requires_first_last_frame(
        enhanced: Any, options: dict[str, Any]
    ) -> bool:
        if options.get("first_last_frame") or options.get(
            "requires_first_last_frame"
        ):
            return True
        for reference in getattr(enhanced, "references", None) or []:
            if not isinstance(reference, dict):
                continue
            kind = str(
                reference.get("type") or reference.get("kind") or ""
            ).casefold()
            if (
                "first_last" in kind
                or "first_frame" in kind
                or "last_frame" in kind
                or reference.get("first_frame")
                or reference.get("last_frame")
            ):
                return True
        return False

    def _harness_product_for_route(self, request: GenerationTaskRequest) -> str:
        route_key = str(getattr(request, "route_key", "") or "").strip()
        if route_key and self.model_registry is not None:
            entries = [
                entry
                for entry in self.model_registry.by_route_key(route_key)
                if str(getattr(entry, "status", "") or "").strip().casefold()
                == "active"
            ]
            if entries:
                selected = max(
                    entries,
                    key=lambda entry: int(getattr(entry, "priority", 0) or 0),
                )
                product = str(getattr(selected, "harness_product", "") or "").strip()
                if product:
                    return product
        return request.product

    def _build_routing_context(
        self,
        *,
        request: GenerationTaskRequest,
        profile: Any,
        enhanced: Any,
        harness_result: Any,
        task_id: str,
        trace_id: str,
    ) -> RoutingContext:
        options = getattr(request, "options", None) or {}
        params = harness_result.params
        resolution = (
            params.get("resolution")
            or harness_result.metadata.get("resolution")
            or None
        )
        audio = getattr(enhanced, "audio", None) or {}
        # sync_rules are post-generation guidance for the prompt harness (for
        # example audio/subtitle alignment). They do not make an audio track a
        # hard model capability requirement; only explicit user/prompt audio
        # intent does that. Otherwise a silent video request would be excluded
        # from models whose capabilities correctly report supports_audio=false.
        requirements = RoutingRequirements(
            duration_ms=getattr(enhanced, "duration_ms", None),
            resolution=str(resolution) if resolution else None,
            aspect_ratio=getattr(enhanced, "aspect_ratio", None),
            # Only a video product's ``supports_audio`` describes an audio
            # track. Audio/TTS/music products report it as false because their
            # output *is* audio; prompt wording about sound is content there.
            requires_audio=bool(
                isinstance(audio, dict)
                and audio.get("enabled")
                and audio_track_capability_applies(profile)
            ),
            requires_reference_image=bool(
                material_references(getattr(enhanced, "references", None))
            ),
            requires_first_last_frame=self._requires_first_last_frame(
                enhanced, options
            ),
        )
        configured = (self.settings.provider or "").strip().casefold()
        profile_provider = str(getattr(profile, "provider", "") or "").casefold()
        preferred_provider = options.get("provider")
        if not preferred_provider:
            if configured and configured != "mock":
                preferred_provider = configured
            elif profile_provider and profile_provider != "mock":
                preferred_provider = profile_provider
        preferred_model = request.model or options.get("model") or None
        if (
            not preferred_model
            and profile_provider
            and profile_provider != "mock"
        ):
            preferred_model = getattr(profile, "model_name", None) or None
        route_key = str(getattr(request, "route_key", None) or "").strip() or None
        chain_text = str(self.settings.model_fallback_chain or "")
        fallback_chain = [
            item.strip() for item in chain_text.split(",") if item.strip()
        ]
        return RoutingContext(
            task_id=task_id,
            trace_id=trace_id,
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            project_id=request.project_id,
            product=request.product,
            requirements=requirements,
            preferred_provider=str(preferred_provider)
            if preferred_provider
            else None,
            preferred_model=str(preferred_model) if preferred_model else None,
            preferred_route_key=route_key,
            strategy=options.get("routing_strategy")
            or self.settings.model_routing_strategy,
            fallback_chain=fallback_chain,
        )

    def _retry_resolution(self, quality_result: Any) -> dict[str, Any]:
        failure_modes = list(
            getattr(quality_result, "failure_modes", None) or []
        )
        details = getattr(quality_result, "details", None) or {}
        safety = details.get("safety") if isinstance(details, dict) else {}
        if (
            "内容安全风险" in failure_modes
            and isinstance(safety, dict)
            and safety.get("blocked") is False
        ):
            # Legacy simulation_mode=quality_fail adds every mode including
            # the safety label even though the safety scan did not block.
            filtered = [
                mode for mode in failure_modes if mode != "内容安全风险"
            ]
            resolution = self.failure_mode_library.resolve(filtered)
            resolution["ignored_synthetic_nonblocking_safety"] = True
            return resolution
        return self.failure_mode_library.resolve(failure_modes)

    def _maybe_auto_retry(
        self,
        *,
        request: GenerationTaskRequest,
        context: Any,
        task_id: str,
        response: dict[str, Any],
        quality_result: Any,
        retry_count: int,
        retry_root_task_id: str | None,
    ) -> dict[str, Any] | None:
        if not bool(self.settings.auto_retry_enabled):
            return None
        if response.get("status") != "failed_quality_gate":
            return None
        if getattr(quality_result, "decision", None) != "fail":
            return None
        failure_modes = list(getattr(quality_result, "failure_modes", None) or [])
        resolution = self._retry_resolution(quality_result)
        max_attempts = max(0, int(self.settings.auto_retry_max_attempts or 0))
        action = str(resolution.get("retry_action") or "human_review")
        retryable = bool(resolution.get("retryable")) and action not in {
            "none",
            "human_review",
        }
        if not retryable:
            self.audit.log(
                "generation.retry.declined",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trace_id=context.trace_id,
                resource_type="task",
                resource_id=task_id,
                detail={
                    "reason": "non_retryable_failure_mode",
                    "failure_modes": failure_modes,
                    "retry_action": action,
                },
            )
            return None
        if retry_count >= max_attempts:
            self.audit.log(
                "generation.retry.exhausted",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trace_id=context.trace_id,
                resource_type="task",
                resource_id=task_id,
                detail={
                    "retry_count": retry_count,
                    "max_attempts": max_attempts,
                    "retry_reason": action,
                    "failure_modes": failure_modes,
                },
            )
            return None
        retry_options = dict(getattr(request, "options", None) or {})
        retry_options.update(
            {
                "retry_count": retry_count + 1,
                "retry_parent_task_id": task_id,
                "retry_root_task_id": retry_root_task_id or task_id,
                "retry_reason": action,
                "retry_action": action,
                "retry_failure_modes": failure_modes,
            }
        )
        self.audit.log(
            "generation.retry.scheduled",
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            trace_id=context.trace_id,
            resource_type="task",
            resource_id=task_id,
            detail={
                "parent_task_id": task_id,
                "retry_count": retry_count + 1,
                "max_attempts": max_attempts,
                "retry_reason": action,
                "failure_modes": failure_modes,
            },
        )
        retry_request = request.model_copy(update={"options": retry_options})
        return self.run_generation(retry_request)

    def _maybe_record_shadow_eval(
        self,
        *,
        request: GenerationTaskRequest,
        context: Any,
        task_id: str,
        response: dict[str, Any],
        enhanced: Any,
        profile: Any,
        provider_response: Any,
        quality_result: Any,
    ) -> None:
        service = self.shadow_eval_service
        if service is None:
            return
        options = dict(getattr(request, "options", None) or {})
        should, reason, bucket = service.should_evaluate(
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            task_id=task_id,
            trace_id=context.trace_id,
            options=options,
        )
        if not should:
            return
        candidate_version = options.get("shadow_harness_version") or options.get(
            "ab_harness_version"
        )
        candidate_model = options.get("shadow_model") or options.get("ab_model")
        shadow_profile = profile
        shadow_quality = quality_result
        if candidate_version and str(candidate_version) != str(
            getattr(profile, "version", "")
        ):
            try:
                selection = self.harness.select(
                    request.product,
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    override_version=str(candidate_version),
                    grayscale_enabled=False,
                )
                shadow_profile = selection.profile
                self.harness.render(enhanced, shadow_profile)
                shadow_gate = QualityGate(
                    failure_mode_library=self.failure_mode_library
                )
                shadow_quality = shadow_gate.evaluate(
                    provider_response=provider_response,
                    prompt_schema=enhanced,
                    profile=shadow_profile,
                    context={"task_id": task_id, "stage": "shadow_eval"},
                )
            except Exception:
                shadow_profile = profile
                shadow_quality = quality_result
        service.record(
            tenant_id=request.tenant_id,
            task_id=task_id,
            task_type="generation",
            trace_id=context.trace_id,
            reason=reason,
            sample_bucket=bucket,
            primary_decision=getattr(quality_result, "decision", None),
            shadow_decision=getattr(shadow_quality, "decision", None),
            shadow_score=float(
                getattr(shadow_quality, "quality_score", 0.0) or 0.0
            ),
            primary_harness_version=getattr(profile, "version", None),
            candidate_harness_version=getattr(shadow_profile, "version", None),
            primary_model=getattr(provider_response, "model_version", None),
            candidate_model=(
                str(candidate_model) if candidate_model else None
            ),
            result={
                "primary_quality_score": float(
                    getattr(quality_result, "quality_score", 0.0) or 0.0
                ),
                "shadow_quality_score": float(
                    getattr(shadow_quality, "quality_score", 0.0) or 0.0
                ),
                "primary_failure_modes": list(
                    getattr(quality_result, "failure_modes", None) or []
                ),
                "shadow_failure_modes": list(
                    getattr(shadow_quality, "failure_modes", None) or []
                ),
                "shadow_harness_requested": (
                    str(candidate_version) if candidate_version else None
                ),
                "primary_status": response.get("status"),
                "candidate_model": str(candidate_model) if candidate_model else None,
            },
        )

    def _require_managed_task_active(
        self, task_id: str, managed_task: bool
    ) -> None:
        if not managed_task:
            return
        current = self.tasks.get(task_id)
        if current is None or str(current.get("status") or "") == "canceled":
            raise GatewayError(
                "generation task was canceled",
                code="task_canceled",
                status_code=409,
                details={"task_id": task_id},
            )

    def _settle_generation_quota(
        self,
        *,
        request: GenerationTaskRequest,
        task_id: str,
        provider_response: Any,
        provider_request: Any,
        selected_candidate: Any,
        enhanced: Any,
        profile: Any,
        reservation_id: str | None,
    ) -> None:
        if self.quota_service is None:
            return
        try:
            usage_meta = provider_response.metadata.get("usage") or {}
            tokens_used = estimate_tokens(
                usage_meta, provider_request.prompt
            )
            duration_placeholder = int(
                provider_request.params.get("duration_ms")
                or getattr(enhanced, "duration_ms", 0)
                or 0
            )
            model_entry = None
            if self.model_registry is not None:
                try:
                    model_entry = self.model_registry.find(
                        selected_candidate.key
                    )
                except Exception:
                    model_entry = None
            price = dict(
                getattr(model_entry, "price", None)
                or selected_candidate.price
                or {}
            )
            usage_cost = compute_usage_cost(
                price,
                usage_meta,
                duration_ms=duration_placeholder,
            )
            provider_name = getattr(
                provider_response, "provider", selected_candidate.provider
            )
            model_name = getattr(
                provider_response, "model_version", selected_candidate.model
            )
            settled_id = None
            if reservation_id:
                settled_id = self.quota_service.settle(
                    reservation_id,
                    tokens=tokens_used,
                    duration_ms=duration_placeholder,
                    cost_amount=float(usage_cost["cost"] or 0.0),
                    provider=provider_name,
                    model=model_name,
                    task_id=task_id,
                    harness_version=getattr(profile, "version", None),
                    canvas_id=getattr(request, "canvas_id", None),
                    currency=str(usage_cost.get("currency") or "CNY"),
                )
            if settled_id is None:
                self.quota_service.record(
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    project_id=request.project_id,
                    provider=provider_name,
                    model=model_name,
                    tokens=tokens_used,
                    duration_ms=duration_placeholder,
                    cost_placeholder=float(
                        selected_candidate.estimated_cost or 0.0
                    ),
                    cost_amount=usage_cost["cost"],
                    status="ok",
                    task_id=task_id,
                    harness_version=getattr(profile, "version", None),
                    canvas_id=getattr(request, "canvas_id", None),
                    currency=str(usage_cost.get("currency") or "CNY"),
                )
        except Exception:
            pass

    def _suspend_for_provider_poll(
        self, *, provider_response: Any, finish_args: dict[str, Any]
    ) -> dict[str, Any]:
        provider_task_id = str(provider_response.metadata.get("provider_task_id") or "")
        if not provider_task_id:
            raise GatewayError(
                "provider pending response has no task id",
                code="provider_protocol_error",
                status_code=502,
            )
        request = finish_args["request"]
        task_id = str(finish_args["task_id"])
        state = {
            "enhanced": finish_args["enhanced"].model_dump(mode="json"),
            "memory_refs": [_as_dict(ref) for ref in finish_args["memory_refs"]],
            "profile": finish_args["profile"].model_dump(mode="json"),
            "selection": finish_args["selection"].model_dump(mode="json"),
            "selection_summary": finish_args["selection_summary"],
            "harness_result": finish_args["harness_result"].model_dump(mode="json"),
            "gate_context": finish_args["gate_context"],
            "precheck": finish_args["precheck"].model_dump(mode="json"),
            "provider_request": finish_args["provider_request"].model_dump(mode="json"),
            "provider_latency_ms": finish_args["provider_latency_ms"],
            "selected_candidate": finish_args["selected_candidate"].model_dump(mode="json"),
            "routing_summary": finish_args["routing_summary"],
            "routing_degraded": finish_args["routing_degraded"],
            "quota_state": finish_args["quota_state"],
            "reservation_id": finish_args["reservation_id"],
            "retry_count": finish_args["retry_count"],
            "retry_parent_task_id": finish_args["retry_parent_task_id"],
            "retry_root_task_id": finish_args["retry_root_task_id"],
            "request_options": finish_args["request_options"],
            "input_guard_result": finish_args["input_guard_result"],
        }
        self.pending_store.save(
            task_id=task_id,
            tenant_id=str(request.tenant_id),
            provider=str(provider_response.provider or finish_args["selected_candidate"].provider),
            provider_task_id=provider_task_id,
            state=state,
        )
        self.audit.log(
            "generation.polling.deferred",
            tenant_id=str(request.tenant_id),
            user_id=str(request.user_id),
            trace_id=str(finish_args["trace_id"]),
            resource_type="task",
            resource_id=task_id,
            detail={
                "provider": str(provider_response.provider),
                "provider_task_id": provider_task_id,
            },
        )
        return {
            "task_id": task_id,
            "trace_id": finish_args["trace_id"],
            "status": "polling",
            "provider": str(provider_response.provider),
            "provider_task_id": provider_task_id,
            "accepted": True,
        }

    def _resume_pending_generation(
        self,
        *,
        request: GenerationTaskRequest,
        task_id: str,
        trace_id: str,
        pending: dict[str, Any],
    ) -> dict[str, Any]:
        started_perf = time.perf_counter()
        outcome = "failed"
        state = pending.get("state") or {}
        provider_task_id = str(pending.get("provider_task_id") or "")
        try:
            self._require_managed_task_active(task_id, True)
            provider_request = ProviderRequest.model_validate(state.get("provider_request") or {})
            provider_name = str(pending.get("provider") or provider_request.provider)
            finder = getattr(self.providers, "find", None)
            provider = finder(provider_name) if callable(finder) else self.providers.get(provider_name)
            query_task = getattr(provider, "query_task", None)
            if provider is None or not callable(query_task):
                raise GatewayError(
                    "provider does not support asynchronous task queries",
                    code="provider_polling_unsupported",
                    status_code=409,
                )
            try:
                provider_response = query_task(provider_request, provider_task_id)
            except ProviderFailure as exc:
                self.pending_store.delete(task_id)
                self.audit.log(
                    "provider.call.failed",
                    tenant_id=str(request.tenant_id),
                    user_id=str(request.user_id),
                    trace_id=trace_id,
                    resource_type="task",
                    resource_id=task_id,
                    status="error",
                    detail={**exc.to_dict(), "provider_task_id": provider_task_id},
                )
                raise GatewayError(
                    "provider asynchronous task failed",
                    code=exc.code or "provider_job_failed",
                    status_code=exc.status_code or 502,
                    details={**exc.to_dict(), "provider_task_id": provider_task_id},
                ) from exc
            if provider_response is None:
                self.pending_store.record_poll(task_id)
                outcome = "polling"
                return {
                    "task_id": task_id,
                    "trace_id": trace_id,
                    "status": "polling",
                    "provider": provider_name,
                    "provider_task_id": provider_task_id,
                    "accepted": True,
                }
            finish_args = {
                "request": request,
                "task_id": task_id,
                "trace_id": trace_id,
                "provider_request": provider_request,
                "enhanced": PromptSchema.model_validate(state.get("enhanced") or {}),
                "memory_refs": [MemoryRef.model_validate(item) for item in (state.get("memory_refs") or [])],
                "profile": HarnessProfile.model_validate(state.get("profile") or {}),
                "selection": HarnessSelection.model_validate(state.get("selection") or {}),
                "selection_summary": state.get("selection_summary") or {},
                "harness_result": HarnessResult.model_validate(state.get("harness_result") or {}),
                "gate_context": state.get("gate_context") or {},
                "precheck": QualityResult.model_validate(state.get("precheck") or {}),
                "provider_latency_ms": float(state.get("provider_latency_ms") or 0.0),
                "selected_candidate": RoutingCandidate.model_validate(state.get("selected_candidate") or {}),
                "routing_summary": state.get("routing_summary") or {},
                "routing_degraded": bool(state.get("routing_degraded")),
                "quota_state": state.get("quota_state"),
                "reservation_id": state.get("reservation_id"),
                "retry_count": int(state.get("retry_count") or 0),
                "retry_parent_task_id": state.get("retry_parent_task_id"),
                "retry_root_task_id": state.get("retry_root_task_id"),
                "request_options": state.get("request_options") or {},
                "input_guard_result": state.get("input_guard_result"),
                "managed_task": True,
            }
            response = self._finish_generation(provider_response=provider_response, **finish_args)
            self.pending_store.delete(task_id)
            outcome = str(response.get("status") or "succeeded")
            return response
        except GatewayError:
            self.pending_store.delete(task_id)
            log_event(
                "task.generation.failed",
                level="error",
                task_id=task_id,
                error_type="gateway_error",
            )
            raise
        except Exception as exc:
            self.pending_store.delete(task_id)
            self.audit.log(
                "generation.failed",
                tenant_id=str(request.tenant_id),
                user_id=str(request.user_id),
                trace_id=trace_id,
                resource_type="task",
                resource_id=task_id,
                status="error",
                detail={"error": type(exc).__name__},
            )
            raise GatewayError(
                "generation pipeline failed", code="internal_error", status_code=500
            ) from exc
        finally:
            duration_ms = (time.perf_counter() - started_perf) * 1000
            if self.metrics is not None:
                try:
                    self.metrics.record_task("generation", outcome, duration_ms)
                except Exception:
                    pass
            log_event(
                "task.generation.finished",
                task_id=task_id,
                status=outcome,
                duration_ms=round(duration_ms, 2),
            )

    def _finish_generation(
        self,
        *,
        request: GenerationTaskRequest,
        task_id: str,
        trace_id: str,
        provider_response: Any,
        provider_request: Any,
        enhanced: Any,
        memory_refs: list[Any],
        profile: Any,
        selection: Any,
        selection_summary: dict[str, Any],
        harness_result: Any,
        gate_context: dict[str, Any],
        precheck: Any,
        provider_latency_ms: float,
        selected_candidate: Any,
        routing_summary: dict[str, Any],
        routing_degraded: bool,
        quota_state: dict[str, Any] | None,
        reservation_id: str | None,
        retry_count: int,
        retry_parent_task_id: Any,
        retry_root_task_id: Any,
        request_options: dict[str, Any],
        input_guard_result: dict[str, Any] | None,
        managed_task: bool,
    ) -> dict[str, Any]:
        context = RequestContext(
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            trace_id=trace_id,
            task_id=task_id,
        )
        self._settle_generation_quota(
            request=request,
            task_id=task_id,
            provider_response=provider_response,
            provider_request=provider_request,
            selected_candidate=selected_candidate,
            enhanced=enhanced,
            profile=profile,
            reservation_id=reservation_id,
        )
        options = getattr(request, "options", None) or {}
        priority_requested = (
            options.get("deep_judge") is True
            or options.get("deep_judge_requested") is True
            or str(options.get("priority") or "").casefold()
            in {"high", "critical"}
        )
        if priority_requested:
            try:
                provider_response.metadata["deep_judge_requested"] = True
            except Exception:
                pass

        self._require_managed_task_active(task_id, managed_task)
        quality_result = self.quality.evaluate(
            provider_response=provider_response,
            prompt_schema=enhanced,
            profile=profile,
            context=gate_context,
        )
        if (
            getattr(self.settings, "compliance_enabled", True)
            and getattr(self.settings, "prompt_injection_guard_enabled", True)
            and self.input_guard is not None
        ):
            try:
                output_guard = self.input_guard.check_output(
                    str(getattr(provider_response, "content", "") or "")
                )
            except Exception:
                output_guard = None
            if output_guard and output_guard.get("decision") in {"block", "suspect"}:
                self.audit.log(
                    "safety.output.flagged",
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    trace_id=context.trace_id,
                    resource_type="task",
                    resource_id=task_id,
                    status="warning",
                    detail={
                        "risk_level": output_guard.get("risk_level"),
                        "decision": output_guard.get("decision"),
                        "categories": output_guard.get("categories") or [],
                        "rule_hits": output_guard.get("rule_hits") or [],
                        "findings": output_guard.get("findings") or {},
                        "stage": "output",
                    },
                )
                if self.metrics is not None:
                    try:
                        self.metrics.incr(
                            "compliance.prompt_injection.output_blocked"
                            if output_guard.get("blocked")
                            else "compliance.prompt_injection.output_suspect"
                        )
                    except Exception:
                        pass
                modes = list(quality_result.failure_modes)
                if "内容安全风险" not in modes:
                    modes.append("内容安全风险")
                details = dict(quality_result.details or {})
                details["output_guard"] = output_guard
                quality_result = quality_result.model_copy(
                    update={
                        "failure_modes": modes,
                        "decision": "fail"
                        if output_guard.get("blocked")
                        else (
                            "fail"
                            if quality_result.decision == "fail"
                            else "suspect"
                        ),
                        "retry_action": "human_review",
                        "human_review_required": True,
                        "details": details,
                    }
                )
        quality_id = self.quality.persist(
            tenant_id=request.tenant_id,
            task_id=task_id,
            target_type="generation",
            target_id=task_id,
            result=quality_result,
        )
        self.audit.log(
            "quality.evaluated",
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            trace_id=context.trace_id,
            resource_type="quality_evaluation",
            resource_id=quality_id,
            status="ok" if quality_result.decision == "pass" else "warning",
            detail={
                "decision": quality_result.decision,
                "quality_score": quality_result.quality_score,
                "failure_modes": quality_result.failure_modes,
                "retry_action": quality_result.retry_action,
            },
        )
        log_event(
            "quality.evaluated",
            task_id=task_id,
            decision=quality_result.decision,
            quality_score=quality_result.quality_score,
            fast_gate_executed=bool(
                (quality_result.details.get("fast_gate") or {}).get("executed")
            ),
            deep_judge_executed=bool(
                (quality_result.details.get("deep_judge") or {}).get("executed")
            ),
            degraded=bool(quality_result.details.get("degraded")),
        )

        response = self.postprocessor.build(
            task_id=task_id,
            trace_id=context.trace_id,
            enhanced_schema=enhanced,
            memory_refs=memory_refs,
            harness_result=harness_result,
            provider_response=provider_response,
            quality=quality_result,
        )
        response["provider_telemetry"] = {
            "provider": getattr(provider_response, "provider", "mock"),
            "model": getattr(provider_response, "model_version", provider_request.model),
            "latency_ms": provider_latency_ms,
            "cost_placeholder": 0.0,
            "worker_cost_placeholder": 0.0,
            "total_cost_placeholder": 0.0,
            "degraded": bool(provider_response.metadata.get("degraded")),
            "routing_reason": routing_summary["reason"],
            "routing_candidate_reason": selected_candidate.reason,
            "route_target_provider": selected_candidate.provider,
            "route_target_model": selected_candidate.model,
            "routing_cost_placeholder": float(
                selected_candidate.estimated_cost or 0.0
            ),
            "routing_degraded": bool(routing_degraded),
        }
        response["routing"] = routing_summary
        response["harness_version"] = getattr(profile, "version", None)
        response["harness_selection"] = selection_summary
        response["quota_state"] = quota_state
        response["degraded"] = bool(
            provider_response.metadata.get("degraded")
            or getattr(selection, "degraded", False)
        )
        failure_resolution = None
        if quality_result.failure_modes:
            try:
                failure_resolution = self._retry_resolution(quality_result)
            except Exception:
                failure_resolution = None
        max_retry_attempts = max(
            0, int(self.settings.auto_retry_max_attempts or 0)
        )
        retry_action = (
            str(failure_resolution.get("retry_action") or "none")
            if failure_resolution
            else "none"
        )
        will_retry = bool(
            self.settings.auto_retry_enabled
            and response["status"] == "failed_quality_gate"
            and failure_resolution
            and failure_resolution.get("retryable")
            and retry_action not in {"none", "human_review"}
            and retry_count < max_retry_attempts
        )
        response["retry_count"] = retry_count
        response["retry_reason"] = request_options.get("retry_reason")
        response["auto_retry"] = {
            "enabled": bool(self.settings.auto_retry_enabled),
            "attempt": retry_count,
            "max_attempts": max_retry_attempts,
            "retry_reason": request_options.get("retry_reason"),
            "retry_action": retry_action,
            "retryable": bool(
                failure_resolution.get("retryable")
                if failure_resolution
                else False
            ),
            "will_retry": will_retry,
        }
        if retry_parent_task_id:
            response["parent_task_id"] = str(retry_parent_task_id)
        if retry_root_task_id:
            response["root_task_id"] = str(retry_root_task_id)
        response["precheck"] = precheck.model_dump()
        if input_guard_result and input_guard_result.get("decision") == "suspect":
            response["safety_review"] = {
                "required": True,
                "decision": "suspect",
                "risk_level": input_guard_result.get("risk_level"),
                "categories": input_guard_result.get("categories") or [],
                "reason": "prompt_injection_suspect",
            }
        response["cost_placeholder"] = {
            "provider": {
                "cost_placeholder": 0.0,
                "calls": 1,
                "currency": "placeholder",
            },
            "worker": {
                "cost_placeholder": 0.0,
                "unit": "task",
                "currency": "placeholder",
            },
            "total_cost_placeholder": 0.0,
            "note": "V2-4 cost fields are placeholders only.",
        }

        with self.db.transaction():
            memory_text, memory_type = self._build_memory_text(
                request=request,
                enhanced=enhanced,
                provider_response=provider_response,
                quality_result=quality_result,
            )
            self._require_managed_task_active(task_id, managed_task)
            previous_memory_events: list[dict[str, Any]] = []
            if managed_task:
                previous_memory_events = self.db.fetchall(
                    "SELECT memory_id, candidate_id, decision FROM memory_write_event "
                    "WHERE tenant_id = ? AND (task_id = ? OR batch_id = ?) ORDER BY created_at",
                    (request.tenant_id, task_id, task_id),
                )
            if previous_memory_events:
                previous_memory = previous_memory_events[-1]
                response["memory_write"] = {
                    "written": bool(previous_memory.get("memory_id")),
                    "memory_id": previous_memory.get("memory_id"),
                    "candidate_id": previous_memory.get("candidate_id"),
                    "decision": previous_memory.get("decision"),
                    "dedup_decision": None,
                    "dedup_relation_id": None,
                    "idempotent_replay": True,
                }
            else:
                memory_write = self.memory.write(
                    content=memory_text,
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    project_id=request.project_id,
                    canvas_id=request.canvas_id,
                    memory_type=memory_type,
                    scope="project",
                    metadata={
                        "task_id": task_id,
                        "trace_id": context.trace_id,
                        "quality_decision": quality_result.decision,
                        "quality_score": quality_result.quality_score,
                        "confidence": quality_result.quality_score,
                        "failure_modes": quality_result.failure_modes,
                        "batch_id": task_id,
                    },
                    source_type="generation_task",
                    source_id=task_id,
                    task_id=task_id,
                    title=f"生成任务 {task_id}",
                    batch_id=task_id,
                )
                candidate = getattr(memory_write, "candidate", None)
                response["memory_write"] = {
                    "written": getattr(memory_write, "written", False),
                    "memory_id": getattr(getattr(memory_write, "memory", None), "id", None),
                    "candidate_id": (
                        candidate.get("id") if isinstance(candidate, dict) else None
                    ),
                    "decision": getattr(
                        getattr(memory_write, "evaluation", None), "decision", None
                    ),
                    "dedup_decision": getattr(
                        getattr(memory_write, "dedup", None), "decision", None
                    ),
                    "dedup_relation_id": getattr(
                        getattr(memory_write, "dedup", None), "relation_id", None
                    ),
                }
            self.audit.log(
                "memory.write.evaluated",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trace_id=context.trace_id,
                resource_type="generation_task",
                resource_id=task_id,
                detail=response["memory_write"],
            )

            self._save_generation_task(
                task_id=task_id,
                request=request,
                enhanced=enhanced,
                memory_refs=memory_refs,
                profile=profile,
                provider_response=provider_response,
                quality_result=quality_result,
                response=response,
            )

        final_status = (
            "failed"
            if response["status"] == "failed_quality_gate"
            else response["status"]
        )
        if not managed_task:
            self.tasks.update(
                task_id,
                status=final_status,
                output=response,
                finished=True,
                error=None
                if response["status"] != "failed_quality_gate"
                else "quality gate failed",
            )
        self.audit.log(
            "response.ready",
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            trace_id=context.trace_id,
            resource_type="task",
            resource_id=task_id,
            status="ok" if response["status"] != "failed_quality_gate" else "error",
            detail={
                "status": response["status"],
                "routing": {
                    "selected_provider": routing_summary.get(
                        "selected_provider"
                    ),
                    "selected_model": routing_summary.get("selected_model"),
                    "reason": routing_summary.get("reason"),
                },
                "harness_version": getattr(profile, "version", None),
                "degraded": bool(response.get("degraded")),
            },
        )
        try:
            self._maybe_record_shadow_eval(
                request=request,
                context=context,
                task_id=task_id,
                response=response,
                enhanced=enhanced,
                profile=profile,
                provider_response=provider_response,
                quality_result=quality_result,
            )
        except Exception:
            pass
        _outcome = response.get("status") or "failed"
        log_event(
            "task.generation.completed",
            task_id=task_id,
            status=_outcome,
            quality_decision=quality_result.decision,
        )
        retried_response = None
        if not managed_task:
            retried_response = self._maybe_auto_retry(
                request=request,
                context=context,
                task_id=task_id,
                response=response,
                quality_result=quality_result,
                retry_count=retry_count,
                retry_root_task_id=retry_root_task_id,
            )
        if retried_response is not None:
            return retried_response
        return response

    def run_generation(
        self,
        request: GenerationTaskRequest,
        *,
        task_id: str | None = None,
        trace_id: str | None = None,
        managed_task: bool = False,
    ) -> dict[str, Any]:
        if managed_task:
            if not task_id:
                raise ValueError("managed_task requires task_id")
            existing_task = self.tasks.get(task_id)
            if (
                existing_task is None
                or str(existing_task.get("tenant_id")) != str(request.tenant_id)
            ):
                raise GatewayError(
                    "generation task not found",
                    code="task_not_found",
                    status_code=404,
                    details={"task_id": task_id},
                )
        context = self.ingress.begin(
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            operation="generation.create",
            task_id=task_id,
            trace_id=trace_id,
        )
        task_id = context.task_id
        set_trace_id(context.trace_id)
        if managed_task:
            pending = self.pending_store.load(task_id)
            if pending is not None:
                return self._resume_pending_generation(
                    request=request,
                    task_id=task_id,
                    trace_id=context.trace_id,
                    pending=pending,
                )
        _metric_started = time.perf_counter()
        _outcome = "failed"
        request_options = dict(getattr(request, "options", None) or {})
        input_guard_result: dict[str, Any] | None = None
        try:
            retry_count = max(0, int(request_options.get("retry_count") or 0))
        except (TypeError, ValueError):
            retry_count = 0
        retry_parent_task_id = request_options.get("retry_parent_task_id")
        retry_root_task_id = request_options.get("retry_root_task_id") or retry_parent_task_id

        def _mark_failed(message: str) -> None:
            if not managed_task:
                self.tasks.update(
                    task_id, status="failed", error=message, finished=True
                )

        if not managed_task:
            self.tasks.create(
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                task_type="generation",
                status="running",
                parent_task_id=(
                    str(retry_parent_task_id) if retry_parent_task_id else None
                ),
                depth=retry_count,
                input_data={**request.model_dump(), "trace_id": context.trace_id},
                task_id=task_id,
                pipeline_version="generation-pipeline-v1",
                trigger_type="auto_retry" if retry_parent_task_id else "initial",
            )
            if retry_parent_task_id:
                try:
                    from app.domain.ids import new_id as _new_id

                    self.db.execute(
                        """
                        INSERT INTO lineage
                          (id, tenant_id, child_type, child_id, parent_type, parent_id,
                           relation, depth, metadata_json, created_at)
                        VALUES (?, ?, 'task', ?, 'task', ?, 'auto_retry_of', ?, ?, datetime('now'))
                        """,
                        (
                            _new_id("lineage"),
                            request.tenant_id,
                            task_id,
                            str(retry_parent_task_id),
                            retry_count,
                            json.dumps(
                                {
                                    "retry_count": retry_count,
                                    "retry_reason": request_options.get("retry_reason"),
                                },
                                ensure_ascii=False,
                            ),
                        ),
                    )
                except Exception:
                    pass
            self.tasks.update(task_id, started=True)
        log_event(
            "task.generation.started",
            task_id=task_id,
            task_type="generation",
        )
        self._require_managed_task_active(task_id, managed_task)

        try:
            overrides: dict[str, Any] = {}
            if (
                getattr(self.settings, "compliance_enabled", True)
                and getattr(self.settings, "prompt_injection_guard_enabled", True)
                and self.input_guard is not None
            ):
                input_guard_result = self.input_guard.check(
                    request.raw_prompt, stage="input"
                )
                if input_guard_result.get("decision") in {"block", "suspect"}:
                    guard_detail = {
                        "risk_level": input_guard_result.get("risk_level"),
                        "categories": input_guard_result.get("categories") or [],
                        "rule_hits": input_guard_result.get("rule_hits") or [],
                        "findings": input_guard_result.get("findings") or {},
                        "stage": "input",
                    }
                    self.audit.log(
                        "safety.injection.detected",
                        tenant_id=request.tenant_id,
                        user_id=request.user_id,
                        trace_id=context.trace_id,
                        resource_type="task",
                        resource_id=task_id,
                        status="warning",
                        detail=guard_detail,
                    )
                    if self.metrics is not None:
                        try:
                            self.metrics.incr(
                                "compliance.prompt_injection.blocked"
                                if input_guard_result.get("blocked")
                                else "compliance.prompt_injection.suspect"
                            )
                        except Exception:
                            pass
                    guard_safety = {
                        "stage": "input",
                        "decision": input_guard_result.get("decision"),
                        "allowed": not input_guard_result.get("blocked"),
                        "blocked": bool(input_guard_result.get("blocked")),
                        "categories": input_guard_result.get("categories") or [],
                        "findings": input_guard_result.get("findings") or {},
                        "pii_types": [],
                        "backend": "rule",
                        "degraded": False,
                    }
                    guard_quality = QualityResult(
                        quality_score=0.0,
                        overall_score=0.0,
                        modality_scores={},
                        cross_modal_scores={},
                        failure_modes=["内容安全风险"],
                        decision="fail" if input_guard_result.get("blocked") else "suspect",
                        retry_action="human_review",
                        human_review_required=True,
                        details={
                            "stage": "input_injection_guard",
                            "safety": guard_safety,
                            "injection_guard": input_guard_result,
                        },
                    )
                    guard_eval_id = self.quality.persist(
                        tenant_id=request.tenant_id,
                        task_id=task_id,
                        target_type="generation_precheck",
                        target_id=task_id,
                        result=guard_quality,
                    )
                    if input_guard_result.get("blocked"):
                        self.audit.log(
                            "safety.blocked",
                            tenant_id=request.tenant_id,
                            user_id=request.user_id,
                            trace_id=context.trace_id,
                            resource_type="quality_evaluation",
                            resource_id=guard_eval_id,
                            status="warning",
                            detail={
                                **guard_detail,
                                "quality_evaluation_id": guard_eval_id,
                            },
                        )
                        _mark_failed("input safety blocked")
                        raise ValidationError(
                            "内容安全风险",
                            details={
                                "failure_modes": ["内容安全风险"],
                                "safety_categories": input_guard_result.get("categories") or [],
                                "safety_decision": "block",
                                "risk_level": input_guard_result.get("risk_level"),
                            },
                        ) from None
            for key in ("duration_ms", "aspect_ratio", "audio", "subtitles", "references"):
                value = getattr(request, key)
                if value is not None:
                    overrides[key] = value
            # RightHand forwards the complete media DTO; provider model options
            # may live at the top level or under options/settings. Resolve them
            # with independent fallbacks and let the top level win.
            requested_resolution = _requested_resolution(
                getattr(request, "parameters", None)
            )
            if requested_resolution is not None:
                overrides["resolution"] = requested_resolution

            parsed = self.parser.parse(request.raw_prompt, overrides=overrides)
            self.audit.log(
                "prompt.parsed",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trace_id=context.trace_id,
                resource_type="task",
                resource_id=task_id,
                detail={
                    "raw_prompt_sha256": sha256_text(request.raw_prompt),
                    "parsed": parsed.model_dump(),
                },
            )

            enhanced = self.enhancer.enhance(parsed)
            memory_refs = self.memory.recall(
                query=request.raw_prompt,
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                project_id=request.project_id,
                canvas_id=request.canvas_id,
                scope="project",
                memory_types=None,
                top_k=self.settings.max_recall_items,
            )
            enhanced = self.memory.inject(memory_refs, enhanced)
            self.audit.log(
                "memory.recall.injected",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trace_id=context.trace_id,
                resource_type="task",
                resource_id=task_id,
                detail={
                    "memory_refs": [
                        _as_dict(ref).get("memory_id") for ref in memory_refs
                    ],
                    "count": len(memory_refs),
                },
            )

            override_version, override_profile_id = (
                self._extract_harness_overrides(request)
            )
            harness_product = self._harness_product_for_route(request)
            selection = self.harness.select(
                harness_product,
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                override_version=override_version,
                override_profile_id=override_profile_id,
                grayscale_enabled=self.settings.harness_grayscale_enabled,
            )
            profile = selection.profile
            # For an explicit model route, the model registry is the single
            # authority for capability limits (duration/aspect/resolution/...).
            # Harness profiles only contribute prompt template and mapping;
            # stale values in a Harness profile must not override the route.
            if str(getattr(request, "route_key", "") or "").strip() and self.model_registry is not None:
                entries = self.model_registry.by_route_key(str(request.route_key).strip())
                active = [
                    entry
                    for entry in entries
                    if str(getattr(entry, "status", "") or "").strip().casefold() == "active"
                ]
                if active:
                    entry = max(active, key=lambda item: int(getattr(item, "priority", 0) or 0))
                    registry_caps = entry.capabilities.model_dump()
                    merged = dict(getattr(profile, "capabilities", {}) or {})
                    max_duration = registry_caps.get("max_duration_ms")
                    has_duration = isinstance(max_duration, (int, float)) and max_duration > 0
                    if has_duration:
                        # Harness JSONs may carry multiple legacy aliases for the
                        # same range. Remove all of them before applying the
                        # registry authority, otherwise the first alias wins.
                        for alias in (
                            "duration_ms", "duration", "duration_range", "duration_range_ms",
                            "duration_bounds", "duration_limits", "minimum_duration_ms",
                            "duration_min_ms", "min_duration", "minimum_duration",
                            "maximum_duration_ms", "duration_max_ms", "max_duration",
                            "maximum_duration",
                        ):
                            merged.pop(alias, None)
                    for key in ("min_duration_ms", "max_duration_ms"):
                        value = registry_caps.get(key)
                        if isinstance(value, (int, float)) and value >= 0 and not (
                            key == "max_duration_ms" and value <= 0
                        ):
                            merged[key] = int(value)
                    for key in ("resolutions", "aspect_ratios"):
                        value = registry_caps.get(key)
                        if isinstance(value, list) and value:
                            merged[key] = list(value)
                    for key, value in registry_caps.items():
                        if key in {"min_duration_ms", "max_duration_ms", "resolutions", "aspect_ratios"}:
                            continue
                        if value is None or (isinstance(value, (list, dict)) and not value):
                            continue
                        # Carry every model-registry constraint (not only
                        # duration): modalities, context length, dimensions,
                        # streaming support, audio/reference flags, ...
                        merged[key] = value
                    profile = profile.model_copy(update={"capabilities": merged})
            selection_summary = selection.summary()
            prompt_limit, prompt_model = self._effective_prompt_limit(
                request, profile
            )
            raw_prompt_text = request.raw_prompt.strip()
            _ensure_prompt_within_limit(
                raw_prompt_text, prompt_limit, prompt_model
            )
            if selection.degraded:
                self.audit.log(
                    "harness.selection.degraded",
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    trace_id=context.trace_id,
                    resource_type="harness_profile",
                    resource_id=getattr(profile, "id", None),
                    status="warning",
                    detail=selection_summary,
                )
            include_memory_references = True
            if bool(getattr(self.settings, "prompt_enhancement_enabled", False)):
                include_memory_references = bool(
                    getattr(self.settings, "prompt_enhancement_include_memory", False)
                )
            harness_result = self.harness.render(
                enhanced,
                profile,
                include_memory_references=include_memory_references,
            )
            vendor_prompt = self._bounded_vendor_prompt(
                request, harness_result, prompt_limit
            )
            harness_result.vendor_prompt = vendor_prompt
            harness_result.metadata["prompt_source"] = (
                "user_raw" if vendor_prompt == raw_prompt_text else "harness_enhanced"
            )
            harness_result.metadata["prompt_enhancement_enabled"] = bool(
                getattr(self.settings, "prompt_enhancement_enabled", False)
            )
            harness_result.metadata["prompt_sha256"] = sha256_text(vendor_prompt)
            harness_result.metadata["prompt_length"] = len(vendor_prompt)
            harness_result.metadata["prompt_preview"] = vendor_prompt[:360]
            harness_result.metadata["rendered_prompt_sha256"] = sha256_text(
                harness_result.rendered_prompt
            )
            harness_result.metadata["rendered_prompt_length"] = len(
                harness_result.rendered_prompt
            )
            try:
                validation = self.validator.validate(enhanced, profile, harness_result)
                checks = validation.model_dump()
                checks["harness_selection"] = selection_summary
            except PromptValidationError as exc:
                checks = {"passed": False, "checks": exc.checks, "errors": exc.errors}
                checks["harness_selection"] = selection_summary
                self._save_prompt_run(
                    task_id=task_id,
                    tenant_id=request.tenant_id,
                    raw_prompt=request.raw_prompt,
                    parsed=parsed,
                    enhanced=enhanced,
                    profile=profile,
                    checks=checks,
                    selection=selection,
                )
                _mark_failed("prompt validation failed: " + "; ".join(exc.errors))
                self.audit.log(
                    "prompt.validation.failed",
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    trace_id=context.trace_id,
                    resource_type="task",
                    resource_id=task_id,
                    status="error",
                    detail=checks,
                )
                raise ValidationError(
                    "Prompt validation failed", details={"errors": exc.errors, "checks": exc.checks}
                ) from exc

            prompt_run_id = self._save_prompt_run(
                task_id=task_id,
                tenant_id=request.tenant_id,
                raw_prompt=request.raw_prompt,
                parsed=parsed,
                enhanced=enhanced,
                profile=profile,
                checks=checks,
                selection=selection,
            )
            self.audit.log(
                "prompt.enhanced.harnessed.validated",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trace_id=context.trace_id,
                resource_type="task",
                resource_id=task_id,
                detail={
                    "prompt_run_id": prompt_run_id,
                    "enhanced": True,
                    "harness_version": getattr(profile, "version", None),
                    "harness_profile_id": getattr(profile, "id", None),
                    "harness_status": getattr(profile, "status", None),
                    "harness_selection": selection_summary,
                    "prompt_sha256": harness_result.metadata.get("prompt_sha256"),
                    "checks": checks,
                },
            )

            gate_context = {
                "tenant_id": request.tenant_id,
                "user_id": request.user_id,
                "trace_id": context.trace_id,
                "task_id": task_id,
            }
            precheck = self.quality.precheck(enhanced, context=gate_context)
            precheck_id = self.quality.persist(
                tenant_id=request.tenant_id,
                task_id=task_id,
                target_type="generation_precheck",
                target_id=task_id,
                result=precheck,
            )
            self.audit.log(
                "quality.precheck",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trace_id=context.trace_id,
                resource_type="quality_evaluation",
                resource_id=precheck_id,
                status="ok" if precheck.decision == "pass" else "warning",
                detail={
                    "decision": precheck.decision,
                    "overall_score": precheck.overall_score,
                    "failure_modes": precheck.failure_modes,
                },
            )
            if precheck.decision == "fail":
                _mark_failed("pre-generation quality gate failed")
                raise ValidationError(
                    "pre-generation quality gate failed",
                    details={"failure_modes": precheck.failure_modes},
                )

            provider_request = ProviderRequestMapper.to_provider_request(
                task_id, context.trace_id, harness_result
            )
            provider_request.metadata["capability_code"] = request.capability_code or ""
            provider_request.metadata["binding_code"] = request.binding_code or ""
            if request.parameters:
                provider_request.metadata["capability_parameters"] = dict(request.parameters)
            if request.model:
                provider_request.model = request.model
            simulation_mode = request.options.get("simulation_mode")
            if simulation_mode:
                provider_request.params["simulation_mode"] = simulation_mode
                provider_request.metadata["simulation_mode"] = simulation_mode
            provider_request.metadata["orchestration_options"] = dict(request.options or {})
            provider_request.metadata["defer_polling"] = bool(managed_task)

            routing_context = self._build_routing_context(
                request=request,
                profile=profile,
                enhanced=enhanced,
                harness_result=harness_result,
                task_id=task_id,
                trace_id=context.trace_id,
            )
            preferred_route_key = routing_context.preferred_route_key
            # An explicit route_key is an absolute route instruction: full
            # orchestration must work without requiring the global default-on
            # routing flag. With no route_key the legacy setting still applies.
            routing_enabled = bool(
                self.model_router is not None
                and (self.settings.model_routing_enabled or bool(preferred_route_key))
            )
            if preferred_route_key and not routing_enabled:
                _mark_failed("model routing is disabled for route_key requests")
                raise GatewayError(
                    "route_key requires MEMORY_GATEWAY_MODEL_ROUTING_ENABLED=true",
                    code="model_routing_disabled",
                    status_code=409,
                    details={"route_key": preferred_route_key},
                )
            if preferred_route_key:
                registry = (
                    getattr(self.model_router, "registry", None)
                    or self.model_registry
                )
                if registry is not None and not registry.has_route_key(
                    preferred_route_key
                ):
                    _mark_failed(f"route_key not found: {preferred_route_key}")
                    raise GatewayError(
                        f"route_key not found: {preferred_route_key}",
                        code="route_key_not_found",
                        status_code=404,
                        details={"route_key": preferred_route_key},
                    )
            configured_provider = self.settings.provider.casefold().strip()
            legacy_provider_name = (
                configured_provider
                if configured_provider and configured_provider != "mock"
                else getattr(profile, "provider", "mock")
            )
            legacy_model = provider_request.model or getattr(
                profile, "model_version", ""
            )
            routing_decision = None
            quota_state: dict[str, Any] | None = None
            candidates: list[RoutingCandidate] = []
            attempts_log: list[dict[str, Any]] = []
            degraded_routing = False
            degraded_reason: str | None = None
            selected_candidate: RoutingCandidate | None = None
            provider_response = None
            last_failure: ProviderFailure | None = None
            provider_latency_ms = 0.0

            if routing_enabled:
                routing_decision = self.model_router.select(routing_context)
                quota_state = routing_decision.quota_state
                candidates = list(routing_decision.candidates)
                degraded_routing = bool(routing_decision.degraded)
                degraded_reason = routing_decision.degradation_reason
                if not candidates:
                    quota_blocked = bool(
                        quota_state
                        and quota_state.get("enabled")
                        and quota_state.get("exceeded")
                    )
                    if (
                        not quota_blocked
                        and not preferred_route_key
                        and getattr(self.settings, "provider_fallback_to_mock", False)
                    ):
                        mock_entry = (
                            self.model_registry.find_provider_model("mock")
                            if self.model_registry is not None
                            else None
                        )
                        candidates = [
                            RoutingCandidate(
                                provider="mock",
                                model=(
                                    mock_entry.model_name
                                    if mock_entry is not None
                                    else (legacy_model or "seedance-mock-v1")
                                ),
                                reason="fallback_mock:no_eligible_model",
                            )
                        ]
                        degraded_routing = True
                        degraded_reason = "no_eligible_model"
                    else:
                        self.audit.log(
                            "model.route.failed",
                            tenant_id=request.tenant_id,
                            user_id=request.user_id,
                            trace_id=context.trace_id,
                            resource_type="task",
                            resource_id=task_id,
                            status="error",
                            detail={
                                **routing_decision.summary(),
                                "quota_state": quota_state,
                            },
                        )
                        _mark_failed(
                            "quota_exceeded"
                            if quota_blocked
                            else "provider_unavailable"
                        )
                        raise GatewayError(
                            "no eligible provider or model",
                            code=(
                                "quota_exceeded"
                                if quota_blocked
                                else "provider_unavailable"
                            ),
                            status_code=429 if quota_blocked else 503,
                            details={
                                "routing": routing_decision.summary(),
                                "quota_state": quota_state,
                            },
                        )
            else:
                candidates = [
                    RoutingCandidate(
                        provider=legacy_provider_name,
                        model=legacy_model,
                        reason="legacy_provider_selection",
                    )
                ]
                if self.quota_service is not None:
                    quota_state = self.quota_service.check(
                        tenant_id=request.tenant_id,
                        project_id=request.project_id,
                        user_id=request.user_id,
                    )
                    quota_blocked = bool(
                        quota_state.get("enabled") and quota_state.get("exceeded")
                    )
                    if quota_blocked:
                        if quota_state.get("fallback_to_mock"):
                            mock_entry = (
                                self.model_registry.find_provider_model("mock")
                                if self.model_registry is not None
                                else None
                            )
                            candidates = [
                                RoutingCandidate(
                                    provider="mock",
                                    model=(
                                        mock_entry.model_name
                                        if mock_entry is not None
                                        else legacy_model
                                    ),
                                    reason="quota_fallback_mock",
                                )
                            ]
                            degraded_routing = True
                            degraded_reason = (
                                quota_state.get("reason") or "quota_exceeded"
                            )
                        else:
                            self.audit.log(
                                "model.route.quota_exceeded",
                                tenant_id=request.tenant_id,
                                user_id=request.user_id,
                                trace_id=context.trace_id,
                                resource_type="task",
                                resource_id=task_id,
                                status="error",
                                detail=quota_state,
                            )
                            _mark_failed("quota exceeded")
                            raise GatewayError(
                                "quota exceeded",
                                code="quota_exceeded",
                                status_code=429,
                                details={"quota_state": quota_state},
                            )

            reservation_id: str | None = None
            quota_fallback_active = bool(
                quota_state
                and quota_state.get("exceeded")
                and self.quota_service is not None
                and getattr(self.quota_service, "fallback_to_mock", False)
            )
            if (
                self.quota_service is not None
                and getattr(self.quota_service, "enabled", False)
                and candidates
                and not quota_fallback_active
            ):
                primary = candidates[0]
                estimated_duration = int(
                    provider_request.params.get("duration_ms")
                    or getattr(enhanced, "duration_ms", 0)
                    or 0
                )
                try:
                    reservation = self.quota_service.reserve(
                        tenant_id=request.tenant_id,
                        user_id=request.user_id,
                        project_id=request.project_id,
                        task_id=task_id,
                        calls=1,
                        tokens=estimate_tokens({}, provider_request.prompt),
                        duration_ms=estimated_duration,
                        cost_amount=float(primary.estimated_cost or 0.0),
                    )
                    reservation_id = str(reservation.get("id") or "") or None
                except GatewayError as exc:
                    if exc.code == "quota_exceeded":
                        _mark_failed("quota exceeded")
                    raise
            attempted_keys: set[str] = set()
            terminal_failure: ProviderFailure | None = None

            def _attempt_candidate(candidate: RoutingCandidate) -> None:
                nonlocal provider_response, selected_candidate
                nonlocal provider_latency_ms, last_failure
                nonlocal degraded_routing, degraded_reason
                nonlocal terminal_failure
                key = f"{candidate.provider}:{candidate.model}"
                if key in attempted_keys:
                    return
                breaker_enabled = bool(
                    self.circuit_breaker is not None
                    and getattr(self.circuit_breaker, "enabled", False)
                )
                if breaker_enabled:
                    allowed, breaker_state = self.circuit_breaker.allow(key)
                    if not allowed:
                        attempts_log.append(
                            {
                                "provider": candidate.provider,
                                "model": candidate.model,
                                "key": key,
                                "status": "skipped",
                                "reason": f"circuit_open:{breaker_state}",
                            }
                        )
                        return
                attempted_keys.add(key)
                provider_request.provider = candidate.provider
                provider_request.model = candidate.model
                provider_request.metadata["routing_reason"] = candidate.reason
                if routing_enabled:
                    finder = getattr(self.providers, "find", None)
                    provider = (
                        finder(candidate.provider) if callable(finder) else None
                    )
                    if provider is None:
                        attempts_log.append(
                            {
                                "provider": candidate.provider,
                                "model": candidate.model,
                                "key": key,
                                "status": "skipped",
                                "reason": "provider_not_registered",
                            }
                        )
                        return
                else:
                    try:
                        provider = self.providers.get(candidate.provider)
                    except Exception:
                        attempts_log.append(
                            {
                                "provider": candidate.provider,
                                "model": candidate.model,
                                "key": key,
                                "status": "skipped",
                                "reason": "provider_not_registered",
                            }
                        )
                        return
                self.audit.log(
                    "provider.call.started",
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    trace_id=context.trace_id,
                    resource_type="task",
                    resource_id=task_id,
                    detail={
                        "provider": getattr(
                            provider,
                            "provider_name",
                            candidate.provider,
                        ),
                        "model": provider_request.model,
                        "prompt_sha256": sha256_text(provider_request.prompt),
                        "raw_prompt_field_present": "raw_prompt"
                        in provider_request.model_dump(),
                        "routing_reason": candidate.reason,
                    },
                )
                started = time.perf_counter()
                try:
                    response = provider.invoke(provider_request)
                except ProviderFailure as exc:
                    latency_ms = round(
                        (time.perf_counter() - started) * 1000, 2
                    )
                    last_failure = exc
                    attempts_log.append(
                        {
                            "provider": candidate.provider,
                            "model": candidate.model,
                            "key": key,
                            "status": "failed",
                            "reason": exc.code,
                            "latency_ms": latency_ms,
                        }
                    )
                    if (
                        exc.details.get("submitted") is True
                        or exc.code in {
                            "model_not_found",
                            "capability_not_found",
                            "binding_not_found",
                            "provider_invalid_request",
                            "prompt_too_long",
                            "capability_parameter_invalid",
                            "provider_auth_error",
                        }
                    ):
                        # A bad/unknown request or provider credential cannot
                        # be fixed by retrying a different candidate; surface
                        # it as a business/configuration error.
                        terminal_failure = exc
                        return
                    if breaker_enabled:
                        try:
                            self.circuit_breaker.record_failure(
                                key, reason=exc.code
                            )
                            if self.circuit_breaker.state(key) == "open":
                                self.audit.log(
                                    "provider.circuit.open",
                                    tenant_id=request.tenant_id,
                                    user_id=request.user_id,
                                    trace_id=context.trace_id,
                                    resource_type="provider",
                                    resource_id=key,
                                    status="warning",
                                    detail={
                                        "key": key,
                                        "state": "open",
                                        "reason": exc.code,
                                    },
                                )
                        except Exception:
                            pass
                    if self.metrics is not None:
                        try:
                            self.metrics.record_provider_call(
                                getattr(
                                    provider,
                                    "provider_name",
                                    candidate.provider,
                                ),
                                latency_ms,
                                ok=False,
                            )
                        except Exception:
                            pass
                    if self.quota_service is not None:
                        try:
                            self.quota_service.record(
                                tenant_id=request.tenant_id,
                                user_id=request.user_id,
                                project_id=request.project_id,
                                provider=candidate.provider,
                                model=candidate.model,
                                tokens=0,
                                duration_ms=0,
                                cost_placeholder=0.0,
                                status="failed",
                                task_id=task_id,
                                harness_version=getattr(profile, "version", None),
                                canvas_id=getattr(request, "canvas_id", None),
                                currency=str(
                                    "USD"
                                    or "USD"
                                ),
                            )
                        except Exception:
                            pass
                    self.audit.log(
                        "provider.call.failed",
                        tenant_id=request.tenant_id,
                        user_id=request.user_id,
                        trace_id=context.trace_id,
                        resource_type="task",
                        resource_id=task_id,
                        status="error",
                        detail={
                            **exc.to_dict(),
                            "routing_key": key,
                            "routing_reason": candidate.reason,
                        },
                    )
                    return
                provider_latency_ms = round(
                    (time.perf_counter() - started) * 1000, 2
                )
                provider_response = response
                selected_candidate = candidate
                attempts_log.append(
                    {
                        "provider": candidate.provider,
                        "model": candidate.model,
                        "key": key,
                        "status": "success",
                        "reason": candidate.reason,
                        "latency_ms": provider_latency_ms,
                        "cost_placeholder": float(
                            candidate.estimated_cost or 0.0
                        ),
                    }
                )
                if breaker_enabled:
                    try:
                        self.circuit_breaker.record_success(key)
                    except Exception:
                        pass
                if self.metrics is not None:
                    try:
                        self.metrics.record_provider_call(
                            getattr(
                                provider_response,
                                "provider",
                                candidate.provider,
                            ),
                            provider_latency_ms,
                            ok=True,
                            cost_placeholder=float(
                                candidate.estimated_cost or 0.0
                            ),
                        )
                    except Exception:
                        pass

            for _candidate in list(candidates):
                if (
                    provider_response is not None
                    or terminal_failure is not None
                    or len(attempted_keys) >= 6
                ):
                    break
                self._require_managed_task_active(task_id, managed_task)
                _attempt_candidate(_candidate)

            if provider_response is None and bool(
                getattr(self.settings, "provider_fallback_to_mock", False)
            ) and not routing_context.preferred_route_key:
                mock_attempted = any(
                    key.split(":", 1)[0].casefold() == "mock"
                    for key in attempted_keys
                )
                if not mock_attempted:
                    mock_entry = (
                        self.model_registry.find_provider_model("mock")
                        if self.model_registry is not None
                        else None
                    )
                    mock_candidate = RoutingCandidate(
                        provider="mock",
                        model=(
                            mock_entry.model_name
                            if mock_entry is not None
                            else (legacy_model or "seedance-mock-v1")
                        ),
                        reason="fallback_mock:all_providers_unavailable",
                    )
                    _attempt_candidate(mock_candidate)
                    if provider_response is not None:
                        degraded_routing = True
                        degraded_reason = (
                            "fallback_to_mock:all_providers_unavailable"
                        )

            if provider_response is None:
                if reservation_id and self.quota_service is not None:
                    try:
                        self.quota_service.release(reservation_id)
                    except Exception:
                        pass
                if terminal_failure is not None:
                    _mark_failed(terminal_failure.message)
                    raise GatewayError(
                        terminal_failure.message,
                        code=terminal_failure.code,
                        status_code=terminal_failure.status_code,
                        details=terminal_failure.to_dict(),
                    ) from terminal_failure
                error = last_failure
                error_message = (
                    error.message if error is not None else "provider unavailable"
                )
                _mark_failed(error_message)
                enriched = bool(
                    routing_enabled
                    or (
                        self.circuit_breaker is not None
                        and getattr(self.circuit_breaker, "enabled", False)
                    )
                    or (
                        self.quota_service is not None
                        and getattr(self.quota_service, "enabled", False)
                    )
                )
                if not enriched and error is not None:
                    raise GatewayError(
                        "provider invocation failed",
                        code=error.code,
                        status_code=error.status_code,
                        details=error.to_dict(),
                    ) from error
                details: dict[str, Any] = {
                    "attempts": attempts_log,
                    "routing": (
                        routing_decision.summary()
                        if routing_decision is not None
                        else {
                            "enabled": False,
                            "strategy": None,
                            "fallbacks": [],
                            "degraded": True,
                        }
                    ),
                    "quota_state": quota_state,
                }
                if error is not None:
                    details["last_error"] = error.to_dict()
                failed_attempts = [
                    attempt
                    for attempt in attempts_log
                    if attempt.get("status") == "failed"
                ]
                timeout_only = bool(
                    error is not None
                    and error.code == "provider_timeout"
                    and failed_attempts
                    and all(
                        attempt.get("reason") == "provider_timeout"
                        for attempt in failed_attempts
                    )
                )
                if timeout_only:
                    raise GatewayError(
                        error.message or "all providers timed out",
                        code="provider_timeout",
                        status_code=504,
                        details=details,
                    ) from error
                raise GatewayError(
                    "all providers unavailable",
                    code="provider_unavailable",
                    status_code=503,
                    details=details,
                ) from error

            failed_attempts = [
                attempt
                for attempt in attempts_log
                if attempt.get("status") == "failed"
            ]
            if failed_attempts and not degraded_routing:
                degraded_routing = True
                degraded_reason = (
                    "fallback_after_failure:"
                    f"{failed_attempts[0].get('key')}:"
                    f"{failed_attempts[0].get('reason')}"
                )
            if degraded_routing and not bool(
                provider_response.metadata.get("degraded")
            ):
                provider_response.metadata["degraded"] = True
                provider_response.metadata.setdefault(
                    "degraded_reason",
                    degraded_reason or "routing_degraded",
                )
                provider_response.metadata["provider_status"] = "degraded"
            routing_degraded = bool(
                degraded_routing
                or bool(provider_response.metadata.get("degraded"))
            )
            if routing_degraded and not degraded_reason:
                degraded_reason = provider_response.metadata.get(
                    "degraded_reason"
                ) or "provider_degraded"

            if routing_decision is not None:
                routing_fallbacks = [
                    {
                        "provider": item.provider,
                        "model": item.model,
                        "reason": item.reason,
                    }
                    for item in routing_decision.fallbacks
                ]
            else:
                routing_fallbacks = [
                    {
                        "provider": item.provider,
                        "model": item.model,
                        "reason": item.reason,
                    }
                    for item in candidates
                    if item is not selected_candidate
                ]
            effective_reason = selected_candidate.reason
            if failed_attempts and not effective_reason.startswith(
                "quota_fallback"
            ):
                effective_reason = (
                    f"fallback_after_failure:{failed_attempts[0].get('key')}"
                )
            routing_summary = {
                "enabled": routing_enabled,
                "strategy": (
                    routing_decision.strategy
                    if routing_decision is not None
                    else None
                ),
                "selected_provider": getattr(
                    provider_response,
                    "provider",
                    selected_candidate.provider,
                ),
                "selected_model": getattr(
                    provider_response,
                    "model_version",
                    selected_candidate.model,
                ),
                "route_target_provider": selected_candidate.provider,
                "route_target_model": selected_candidate.model,
                "reason": effective_reason,
                "candidate_reason": selected_candidate.reason,
                "fallbacks": routing_fallbacks,
                "attempts": attempts_log,
                "selection_attempts": (
                    routing_decision.attempts
                    if routing_decision is not None
                    else []
                ),
                "degraded": routing_degraded,
                "degradation_reason": degraded_reason,
                "preferred_provider": routing_context.preferred_provider,
                "preferred_model": routing_context.preferred_model,
                "preferred_route_key": routing_context.preferred_route_key,
            }
            self.audit.log(
                "model.route.selected",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trace_id=context.trace_id,
                resource_type="task",
                resource_id=task_id,
                status="warning" if routing_degraded else "ok",
                detail={
                    "routing_enabled": routing_enabled,
                    "strategy": routing_summary["strategy"],
                    "selected_provider": routing_summary["selected_provider"],
                    "selected_model": routing_summary["selected_model"],
                    "reason": routing_summary["reason"],
                    "fallbacks": routing_fallbacks,
                    "degraded": routing_degraded,
                    "degradation_reason": degraded_reason,
                },
            )
            if self.metrics is not None:
                try:
                    self.metrics.incr(
                        "model.route.selected",
                        provider=routing_summary["selected_provider"],
                        strategy=routing_summary["strategy"] or "legacy",
                    )
                except Exception:
                    pass
            log_event(
                "provider.call.completed",
                provider=getattr(provider_response, "provider", "unknown"),
                latency_ms=provider_latency_ms,
                cost_placeholder=float(
                    selected_candidate.estimated_cost or 0.0
                ),
                degraded=bool(provider_response.metadata.get("degraded")),
                routing_reason=routing_summary["reason"],
            )
            self.audit.log(
                "provider.call.completed",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trace_id=context.trace_id,
                resource_type="task",
                resource_id=task_id,
                status="ok"
                if not provider_response.metadata.get("degraded")
                else "warning",
                detail={
                    "provider": getattr(provider_response, "provider", "mock"),
                    "model": getattr(
                        provider_response,
                        "model_version",
                        provider_request.model,
                    ),
                    "latency_ms": provider_latency_ms,
                    "cost_placeholder": float(
                        selected_candidate.estimated_cost or 0.0
                    ),
                    "degraded": bool(
                        provider_response.metadata.get("degraded")
                    ),
                    "routing_reason": routing_summary["reason"],
                    "routing_candidate_reason": selected_candidate.reason,
                    "routing_strategy": routing_summary["strategy"],
                },
            )
            finish_args = dict(
                request=request,
                task_id=task_id,
                trace_id=context.trace_id,
                provider_request=provider_request,
                enhanced=enhanced,
                memory_refs=memory_refs,
                profile=profile,
                selection=selection,
                selection_summary=selection_summary,
                harness_result=harness_result,
                gate_context=gate_context,
                precheck=precheck,
                provider_latency_ms=provider_latency_ms,
                selected_candidate=selected_candidate,
                routing_summary=routing_summary,
                routing_degraded=routing_degraded,
                quota_state=quota_state,
                reservation_id=reservation_id,
                retry_count=retry_count,
                retry_parent_task_id=retry_parent_task_id,
                retry_root_task_id=retry_root_task_id,
                request_options=request_options,
                input_guard_result=input_guard_result,
                managed_task=managed_task,
            )
            if managed_task and bool(provider_response.metadata.get("pending")):
                _outcome = "polling"
                return self._suspend_for_provider_poll(
                    provider_response=provider_response,
                    finish_args=finish_args,
                )
            response = self._finish_generation(
                provider_response=provider_response, **finish_args
            )
            _outcome = response.get("status") or "failed"
            return response
        except GatewayError:
            log_event(
                "task.generation.failed",
                level="error",
                task_id=task_id,
                error_type="gateway_error",
            )
            raise
        except Exception as exc:
            _mark_failed(str(exc))
            self.audit.log(
                "generation.failed",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trace_id=context.trace_id,
                resource_type="task",
                resource_id=task_id,
                status="error",
                detail={"error": str(exc)},
            )
            raise GatewayError(
                "generation pipeline failed", code="internal_error", status_code=500
            ) from exc
        finally:
            duration_ms = (time.perf_counter() - _metric_started) * 1000
            if self.metrics is not None:
                try:
                    self.metrics.record_task("generation", _outcome, duration_ms)
                except Exception:
                    pass
            log_event(
                "task.generation.finished",
                task_id=task_id,
                status=_outcome,
                duration_ms=round(duration_ms, 2),
            )
