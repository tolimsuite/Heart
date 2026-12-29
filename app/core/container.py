from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.observability.audit import AuditService
from app.core.config.settings import Settings
from app.core.brainid_oidc import BrainIdOidcService
from app.capabilities.generation.orchestration.ingress import IngressGateway
from app.capabilities.media.dedup.service import Deduplicator
from app.infrastructure.dedup.adapters import (
    FallbackTextDeduper,
)
from app.infrastructure.media.backends import MediaBackendConfig
from app.infrastructure.media.fingerprint import build_video_fingerprinter
from app.core.media_factory import build_media_nodes
from app.infrastructure.memory.local_backend import LocalMemoryBackend
from app.infrastructure.memory.mem0_backend import Mem0Backend
from app.infrastructure.memory.reranker import build_reranker
from app.infrastructure.memory.timeline_adapter import build_timeline_adapter
from app.capabilities.memory.memory.service import MemoryService
from app.capabilities.memory.memory.reconcile import MemoryVectorReconciler
from app.infrastructure.persistence.memory_store import MemoryStore
from app.infrastructure.persistence.factory import build_database
from app.infrastructure.persistence.postgres import PostgresDatabase
from app.capabilities.generation.orchestration.orchestrator import GenerationOrchestrator
from app.capabilities.generation.orchestration.generation_jobs import GenerationJobService
from app.capabilities.generation.orchestration.provider_callbacks import ProviderCallbackService
from app.capabilities.generation.orchestration.task_query_service import TaskQueryService
from app.capabilities.generation.orchestration.idempotency import IdempotencyService
from app.capabilities.generation.orchestration.task_lifecycle_service import TaskLifecycleService
from app.infrastructure.tasks.task_engine import (
    SynchronousTaskEngine,
    TaskEngine,
)
from app.infrastructure.persistence.task_repository import TaskRepository
from app.infrastructure.tasks.queue_engine import QueueTaskEngine
from app.infrastructure.tasks.durable_queue_engine import DurableQueueTaskEngine
from app.capabilities.generation.orchestration.video_service import VideoService
from app.capabilities.generation.prompt.harness import HarnessEngine
from app.capabilities.generation.prompt.harness_admin import HarnessAdminService
from app.capabilities.governance.compliance.deletion import ComplianceDeletionService
from app.capabilities.governance.compliance.guards import MemoryPoisonGuard, PromptInjectionGuard
from app.capabilities.governance.compliance.stream import StreamModerationService
from app.capabilities.governance.compliance.url_guard import UrlGuard
from app.capabilities.governance.compliance.virus_scan import VirusScanService
from app.capabilities.governance.compliance.watermark import AigcWatermarkService
from app.capabilities.memory.knowledge_graph.service import KnowledgeGraphService
from app.capabilities.governance.policy.engine import PolicyEngine
from app.capabilities.governance.storage.tiering import StorageTieringService
from app.capabilities.governance.storage.reconcile import ArtifactObjectReconciler
from app.capabilities.governance.security.kms import KmsService
from app.capabilities.governance.admin.provider_credentials import (
    ProviderCredentialResolver,
    ProviderCredentialService,
)
from app.capabilities.governance.admin.model_registry import ModelRegistryAdminService
from app.capabilities.governance.events.bus import EventBusService
from app.capabilities.governance.events.outbox import OutboxService, OutboxWorker
from app.capabilities.governance.scheduler import SchedulerService, SchedulerWorker
from app.capabilities.governance.events.canvas import CanvasSyncService
from app.capabilities.governance.events.webhooks import WebhookDeliveryWorker, WebhookService
from app.capabilities.governance.eval.calibration import CalibrationService
from app.capabilities.governance.security.rate_limit import RateLimiter
from app.capabilities.governance.eval.offline import OfflineEvaluatorRuntime, has_vlmeval_dependency
from app.capabilities.governance.eval.service import OfflineEvalService
from app.capabilities.governance.eval.shadow import ShadowEvalService
from app.capabilities.media.quality.failure_modes import (
    FailureModeLibrary,
    resolve_failure_library_path,
)
from app.capabilities.media.quality.review_service import ReviewDecisionService
from app.capabilities.generation.routing.circuit_breaker import CircuitBreaker
from app.capabilities.generation.routing.quota import QuotaService
from app.capabilities.generation.routing.router import DefaultModelRouter
from app.infrastructure.providers.doubao_adapter import DoubaoProviderAdapter
from app.infrastructure.providers.mock_provider import MockProvider
from app.infrastructure.providers.model_registry_store import ModelRegistryStore
from app.infrastructure.providers.registry import ProviderRegistry
from app.infrastructure.providers.registry_adapter import RegistryProviderAdapter
from app.infrastructure.providers.tokenhub_adapter import TokenHubProviderAdapter
from app.infrastructure.providers.seedance_adapter import SeedanceProviderAdapter
from app.infrastructure.providers.upstream_relay import UpstreamRelay
from app.capabilities.media.quality.gate import QualityGate
from app.capabilities.generation.response.postprocess import ResponsePostProcessor
from app.infrastructure.persistence.database import Database
from app.infrastructure.storage.object_store import ObjectStore, build_object_store
from app.infrastructure.vector.embedding import build_embedding_vector_store
from app.infrastructure.vector.factory import build_vector_store
from app.domain.ports import MemoryBackend, VectorStore
from app.infrastructure.cache.redis_cache import CacheBackend, build_cache
from app.infrastructure.status import DegradationTracker
from app.capabilities.media.video.pipeline import VideoPipeline
from app.capabilities.media.video.versioning import VideoVersionService
from app.capabilities.media.quality.review_queue import ReviewQueueService
from app.core.observability.metrics import MetricsRegistry
from app.core.observability.alert_notification import AlertNotificationService
from app.core.quality_factory import build_quality_runtime


@dataclass
class Container:
    settings: Settings
    db: Database | PostgresDatabase
    audit: AuditService
    ingress: IngressGateway
    object_store: ObjectStore
    vector_store: VectorStore
    memory_backend: MemoryBackend
    cache: CacheBackend
    backend_status: DegradationTracker
    memory_store: MemoryStore
    deduplicator: Deduplicator
    memory_service: MemoryService
    memory_reconciler: MemoryVectorReconciler
    timeline_adapter: Any
    reranker: Any
    model_registry: Any
    model_registry_admin: Any
    model_router: Any
    circuit_breaker: CircuitBreaker
    quota_service: QuotaService
    harness_engine: HarnessEngine
    harness_admin: HarnessAdminService
    provider_registry: ProviderRegistry
    quality_gate: QualityGate
    postprocessor: ResponsePostProcessor
    task_repository: TaskRepository
    task_engine: TaskEngine
    media_backends: MediaBackendConfig
    task_query_service: TaskQueryService
    callback_service: ProviderCallbackService
    orchestrator: GenerationOrchestrator
    generation_job_service: Any
    video_pipeline: VideoPipeline
    video_service: VideoService
    metrics: MetricsRegistry
    quality_runtime: Any
    review_queue: ReviewQueueService
    failure_mode_library: Any
    video_version_service: Any
    offline_eval_service: Any
    calibration_service: Any
    review_decision_service: Any
    shadow_eval_service: Any
    rate_limiter: Any
    brainid_oidc: Any
    event_bus: Any
    outbox_service: OutboxService
    outbox_worker: OutboxWorker
    scheduler_service: SchedulerService
    scheduler_worker: SchedulerWorker
    webhook_service: Any
    webhook_delivery_worker: WebhookDeliveryWorker
    canvas_sync_service: Any
    input_guard: Any
    poison_guard: Any
    watermark_service: Any
    url_guard: Any
    virus_scan_service: Any
    stream_moderation_service: Any
    compliance_service: Any
    kms_service: Any
    policy_engine: Any
    storage_tiering_service: Any
    knowledge_graph_service: Any
    idempotency_service: Any
    task_lifecycle_service: Any
    upstream_relay: UpstreamRelay
    artifact_object_reconciler: ArtifactObjectReconciler
    provider_credential_service: ProviderCredentialService
    provider_credential_resolver: ProviderCredentialResolver
    alert_notification_service: AlertNotificationService


def build_container(settings: Settings) -> Container:
    metrics = MetricsRegistry()
    backend_status = DegradationTracker(metrics=metrics)
    db = build_database(settings, backend_status)
    db.init_schema()
    object_store = build_object_store(settings, tracker=backend_status)
    media_backends = MediaBackendConfig.from_settings(settings)
    vector_store = build_embedding_vector_store(
        build_vector_store(settings, db, backend_status), settings
    )
    cache = build_cache(settings, tracker=backend_status)
    audit = AuditService(db)
    artifact_object_reconciler = ArtifactObjectReconciler(
        db, object_store, audit=audit, metrics=metrics
    )
    kms_service = KmsService(settings)
    provider_credential_service = ProviderCredentialService(db, kms_service, audit=audit)
    provider_credential_resolver = ProviderCredentialResolver(db, kms_service)
    brainid_oidc = BrainIdOidcService(settings, db=db)
    input_guard = PromptInjectionGuard(settings)
    poison_guard = MemoryPoisonGuard(
        db, settings, injection_guard=input_guard
    )
    url_guard = UrlGuard(settings)
    alert_notification_service = AlertNotificationService(
        db, settings, audit=audit, metrics=metrics
    )
    virus_scan_service = VirusScanService(
        settings, audit=audit, metrics=metrics
    )
    stream_moderation_service = StreamModerationService(
        settings, audit=audit, metrics=metrics
    )
    watermark_service = AigcWatermarkService(
        db, settings, audit=audit, metrics=metrics
    )
    compliance_service = ComplianceDeletionService(
        db,
        settings,
        vector_store=vector_store,
        object_store=object_store,
        audit=audit,
        metrics=metrics,
    )
    policy_engine = PolicyEngine(db, settings, audit=audit, metrics=metrics)
    storage_tiering_service = StorageTieringService(
        db, settings, audit=audit, metrics=metrics, object_store=object_store
    )
    knowledge_graph_service = KnowledgeGraphService(
        db, settings, audit=audit, metrics=metrics
    )
    backend_status.register(
        "policy_engine",
        requested="enabled" if settings.policy_engine_enabled else "disabled",
        effective="file" if policy_engine.file_policies else "builtin",
        degraded=bool(policy_engine.degraded),
        reason=";".join(policy_engine.degradation_reasons) or None,
    )
    backend_status.register(
        "storage_tiering",
        requested="enabled" if settings.storage_tiering_enabled else "disabled",
        effective="cold_archive" if settings.storage_tiering_enabled else "disabled",
    )
    kg_info = knowledge_graph_service.info()
    backend_status.register(
        "knowledge_graph",
        requested=kg_info["requested"],
        effective=kg_info["effective"],
        degraded=bool(kg_info["degraded"]),
        reason=kg_info.get("reason"),
    )
    backend_status.register(
        "multimodal",
        requested="enabled" if settings.multimodal_enabled else "disabled",
        effective="enabled" if settings.multimodal_enabled else "disabled",
    )
    backend_status.register(
        "compliance",
        requested="enabled" if settings.compliance_enabled else "disabled",
        effective="rule" if settings.compliance_enabled else "disabled",
    )
    backend_status.register(
        "virus_scan",
        requested=(
            "enabled"
            if settings.virus_scan_enabled
            else "disabled"
        ),
        effective=(
            settings.virus_scan_backend
            if settings.virus_scan_enabled
            else "disabled"
        ),
        degraded=bool(
            settings.virus_scan_enabled
            and (
                str(settings.virus_scan_backend or "mock").casefold() == "mock"
                or str(settings.virus_scan_backend or "mock").casefold() != "clamav"
                or not settings.clamav_host
                or not settings.clamav_port
            )
        ),
        reason=(
            "mock_placeholder"
            if settings.virus_scan_enabled
            and str(settings.virus_scan_backend or "mock").casefold() == "mock"
            else (
                f"unsupported_virus_scan_backend:{settings.virus_scan_backend}"
                if settings.virus_scan_enabled
                and str(settings.virus_scan_backend or "mock").casefold() != "clamav"
                else (
                    "missing_config:clamav"
                    if settings.virus_scan_enabled
                    and str(settings.virus_scan_backend or "mock").casefold() == "clamav"
                    and (not settings.clamav_host or not settings.clamav_port)
                    else None
                )
            )
        ),
    )
    outbox_service = OutboxService(db)
    event_bus = EventBusService(
        db,
        settings,
        audit=audit,
        metrics=metrics,
        on_degrade=backend_status.callback("event_bus"),
    )
    webhook_service = WebhookService(
        db, settings, audit=audit, metrics=metrics
    )
    webhook_delivery_worker = WebhookDeliveryWorker(
        webhook_service,
        poll_interval_seconds=settings.webhook_async_poll_interval_seconds,
    )
    event_bus.attach_webhook_service(webhook_service)
    event_bus.attach_outbox_service(outbox_service)
    event_bus_info = event_bus.info()
    backend_status.register(
        "event_bus",
        requested=event_bus_info["requested"],
        effective=event_bus_info["effective"],
        degraded=bool(event_bus_info["degraded"]),
        reason=event_bus_info.get("reason"),
    )
    backend_status.register(
        "webhook",
        requested="enabled" if settings.webhook_enabled else "disabled",
        effective="http_callback" if settings.webhook_enabled else "disabled",
    )
    canvas_sync_service = CanvasSyncService(
        db, settings, event_bus=event_bus, audit=audit, metrics=metrics
    )
    if settings.canvas_sync_enabled:
        canvas_sync_service.register(event_bus)
    backend_status.register(
        "canvas_sync",
        requested="enabled" if settings.canvas_sync_enabled else "disabled",
        effective="enabled" if settings.canvas_sync_enabled else "disabled",
    )
    rate_limiter = RateLimiter(settings)
    backend_status.register(
        "rate_limit",
        requested="enabled" if settings.rate_limit_enabled else "disabled",
        effective=rate_limiter.backend if settings.rate_limit_enabled else "disabled",
        degraded=bool(settings.rate_limit_enabled and rate_limiter.degraded),
        reason=rate_limiter.degradation_reason,
    )
    kms_status = kms_service.status()
    backend_status.register(
        "kms",
        requested=kms_status["requested"],
        effective=kms_status["effective"],
        degraded=kms_status["degraded"],
        reason=kms_status["reason"],
    )
    ingress = IngressGateway(db, settings, audit)
    ingress.ensure_principal(settings.default_tenant_id, settings.default_user_id)

    failure_mode_library = FailureModeLibrary.load(
        resolve_failure_library_path(settings)
    )
    backend_status.register(
        "failure_mode_library",
        requested="config",
        effective=failure_mode_library.source,
        degraded=failure_mode_library.degraded,
        reason=failure_mode_library.degradation_reason,
    )
    quality_runtime = build_quality_runtime(
        settings=settings,
        db=db,
        audit=audit,
        backend_status=backend_status,
        metrics=metrics,
        embed_fn=getattr(vector_store, "embed", None),
        failure_mode_library=failure_mode_library,
        policy_engine=policy_engine,
    )

    memory_store = MemoryStore(db)
    timeline_adapter = build_timeline_adapter(settings, memory_store, backend_status)
    reranker = build_reranker(settings, backend_status)
    video_fingerprinter = build_video_fingerprinter(settings, object_store=object_store)
    deduplicator = Deduplicator(
        db,
        vector_store,
        text_deduper=FallbackTextDeduper(),
        video_fingerprinter=video_fingerprinter,
        store=memory_store,
    )
    local_memory_backend = LocalMemoryBackend(memory_store, vector_store)
    requested_memory_backend = settings.memory_backend.casefold()
    if requested_memory_backend in {"", "local"}:
        memory_backend: MemoryBackend = local_memory_backend
        backend_status.register(
            "memory_backend", requested="local", effective="local"
        )
    elif requested_memory_backend == "mem0":
        if not settings.mem0_base_url or not settings.mem0_api_key:
            memory_backend = local_memory_backend
            backend_status.register(
                "memory_backend",
                requested="mem0",
                effective="local",
                degraded=True,
                reason="missing_credentials:mem0",
            )
        else:
            memory_backend = Mem0Backend(
                settings.mem0_base_url,
                settings.mem0_api_key,
                store=memory_store,
                vector_store=vector_store,
                fallback=local_memory_backend,
                on_degrade=backend_status.callback("memory_backend"),
            )
            backend_status.register(
                "memory_backend", requested="mem0", effective="mem0"
            )
    else:
        memory_backend = local_memory_backend
        backend_status.register(
            "memory_backend",
            requested=requested_memory_backend or "unknown",
            effective="local",
            degraded=True,
            reason=f"unsupported_memory_backend:{requested_memory_backend}",
        )
    memory_reconciler = MemoryVectorReconciler(memory_store, vector_store)
    memory_service = MemoryService(
        db=db,
        store=memory_store,
        vector_store=vector_store,
        deduplicator=deduplicator,
        audit=audit,
        backend=memory_backend,
        cache=cache if settings.redis_url else None,
        safety=quality_runtime.safety,
        metrics=metrics,
        timeline=timeline_adapter,
        reranker=reranker,
        hybrid_recall_enabled=settings.hybrid_recall_enabled,
        decay_enabled=settings.memory_decay_enabled,
        decay_ttl_days=settings.memory_decay_ttl_days,
        poison_guard=poison_guard,
        multimodal_enabled=settings.multimodal_enabled,
        policy_engine=policy_engine,
    )

    calibration_service = CalibrationService(
        db,
        settings,
        failure_mode_library=failure_mode_library,
        audit=audit,
        metrics=metrics,
    )
    requested_offline = (
        str(settings.offline_eval_backend or "mock").strip().casefold() or "mock"
    )
    if requested_offline in {"mock", "local"}:
        backend_status.register("offline_eval", requested="mock", effective="mock")
    elif requested_offline == "api":
        if not settings.offline_eval_base_url or not settings.offline_eval_api_key:
            backend_status.register(
                "offline_eval",
                requested="api",
                effective="mock",
                degraded=True,
                reason="missing_credentials:offline_eval",
            )
        else:
            backend_status.register("offline_eval", requested="api", effective="api")
    elif requested_offline == "vlmeval":
        if has_vlmeval_dependency() is None:
            backend_status.register(
                "offline_eval",
                requested="vlmeval",
                effective="mock",
                degraded=True,
                reason="missing_dependency:vlmeval",
            )
        else:
            backend_status.register(
                "offline_eval", requested="vlmeval", effective="vlmeval"
            )
    else:
        backend_status.register(
            "offline_eval",
            requested=requested_offline,
            effective="mock",
            degraded=True,
            reason=f"unsupported_offline_eval_backend:{requested_offline}",
        )
    offline_eval_service = OfflineEvalService(
        db,
        OfflineEvaluatorRuntime(settings),
        settings,
        audit=audit,
        metrics=metrics,
        calibration_service=calibration_service,
        event_bus=event_bus,
    )
    review_decision_service = ReviewDecisionService(
        db,
        memory_service,
        failure_mode_library,
        audit=audit,
        metrics=metrics,
    )
    shadow_eval_service = ShadowEvalService(
        db, settings, audit=audit, metrics=metrics, event_bus=event_bus
    )

    harness_engine = HarnessEngine(
        db,
        settings.harness_dir,
        grayscale_enabled=settings.harness_grayscale_enabled,
    )
    harness_engine.load_profile("seedance_mock")
    harness_engine.bootstrap_configured_profiles()
    harness_admin = HarnessAdminService(db, harness_engine, audit)

    provider_registry = ProviderRegistry(
        [
            MockProvider(),
            DoubaoProviderAdapter(settings),
            SeedanceProviderAdapter(settings),
        ]
    )

    model_registry = ModelRegistryStore(
        settings,
        db,
        backend_status,
        refresh_interval_seconds=settings.model_registry_refresh_seconds,
    )

    def _build_registry_adapter(provider_name: str) -> Any:
        adapter_cls = (
            TokenHubProviderAdapter
            if provider_name.casefold() == "tencent"
            else RegistryProviderAdapter
        )
        return adapter_cls(
            provider_name,
            model_registry,
            settings,
            credential_resolver=provider_credential_resolver.resolve,
        )

    known_providers = {
        str(item.get("resolved_name") or "").casefold()
        for item in provider_registry.list_descriptors()
    }
    for provider_name in sorted({entry.provider for entry in model_registry.models}):
        if provider_name.casefold() not in known_providers:
            provider_registry.register(_build_registry_adapter(provider_name))
    model_registry_admin = ModelRegistryAdminService(
        db,
        model_registry,
        audit=audit,
        harness_admin=harness_admin,
        provider_registry=provider_registry,
        adapter_factory=_build_registry_adapter,
    )
    backend_status.register(
        "model_routing",
        requested=(
            settings.model_routing_strategy
            if settings.model_routing_enabled
            else "disabled"
        ),
        effective="enabled" if settings.model_routing_enabled else "disabled",
    )
    backend_status.register(
        "circuit_breaker",
        requested="enabled" if settings.circuit_breaker_enabled else "disabled",
        effective="enabled" if settings.circuit_breaker_enabled else "disabled",
    )
    backend_status.register(
        "quota",
        requested=(
            "enforced"
            if settings.quota_enforcement_enabled
            else "shadow_usage_only"
        ),
        effective=(
            "enforced"
            if settings.quota_enforcement_enabled
            else "shadow_usage_only"
        ),
    )
    backend_status.register(
        "harness_selector",
        requested=(
            "grayscale"
            if settings.harness_grayscale_enabled
            else "active_only"
        ),
        effective=(
            "grayscale"
            if settings.harness_grayscale_enabled
            else "active_only"
        ),
    )

    circuit_breaker = CircuitBreaker(
        enabled=settings.circuit_breaker_enabled,
        failure_threshold=settings.circuit_breaker_failure_threshold,
        cooldown_seconds=settings.circuit_breaker_cooldown_seconds,
        state_db=db if settings.circuit_breaker_shared_state else None,
    )

    def _circuit_on_open(key: str, info: dict[str, Any]) -> None:
        current = backend_status.get("circuit_breaker")
        backend_status.degrade(
            "circuit_breaker",
            requested=current.requested if current else "enabled",
            effective="open",
            reason=f"circuit_open:{key}",
        )
        try:
            audit.log(
                "provider.circuit.open",
                tenant_id=settings.default_tenant_id,
                user_id=settings.default_user_id,
                trace_id="circuit-breaker",
                resource_type="provider",
                resource_id=key,
                status="warning",
                detail={
                    "key": key,
                    "failure_count": info.get("failure_count"),
                    "failure_threshold": info.get("failure_threshold"),
                    "cooldown_seconds": info.get("cooldown_seconds"),
                    "reason": info.get("reason"),
                },
            )
        except Exception:
            pass

    def _circuit_on_close(key: str) -> None:
        current = backend_status.get("circuit_breaker")
        open_keys = [
            name
            for name, row in circuit_breaker.snapshot().get("circuits", {}).items()
            if row.get("state") == "open"
        ]
        if not open_keys:
            backend_status.register(
                "circuit_breaker",
                requested=current.requested if current else "enabled",
                effective="closed",
                degraded=False,
            )
        try:
            audit.log(
                "provider.circuit.closed",
                tenant_id=settings.default_tenant_id,
                user_id=settings.default_user_id,
                trace_id="circuit-breaker",
                resource_type="provider",
                resource_id=key,
                status="ok",
                detail={"key": key},
            )
        except Exception:
            pass

    circuit_breaker.on_open = _circuit_on_open
    circuit_breaker.on_close = _circuit_on_close

    quota_service = QuotaService(
        db,
        enabled=settings.quota_enforcement_enabled,
        window_seconds=settings.quota_window_seconds,
        max_tokens=settings.quota_max_tokens,
        max_duration_ms=settings.quota_max_duration_ms,
        max_calls=settings.quota_max_calls,
        max_cost_amount=settings.quota_max_cost_amount,
        fallback_to_mock=settings.quota_fallback_to_mock,
        audit=audit,
    )
    model_router = DefaultModelRouter(
        registry=model_registry,
        provider_registry=provider_registry,
        circuit_breaker=circuit_breaker,
        quota_service=quota_service,
        strategy=settings.model_routing_strategy,
        enabled=settings.model_routing_enabled,
    )
    quality_gate = quality_runtime.gate
    postprocessor = ResponsePostProcessor()
    task_repository = TaskRepository(db)
    task_query_service = TaskQueryService(
        db=db,
        task_repository=task_repository,
        audit=audit,
    )
    task_engine_mode = settings.task_engine.casefold().strip()
    if task_engine_mode == "durable":
        task_engine: TaskEngine = DurableQueueTaskEngine(
            task_repository,
            db=db,
            workers=settings.queue_workers,
            max_retries=settings.task_retry_max,
            retry_backoff_ms=settings.task_retry_backoff_ms,
            task_timeout_ms=settings.task_timeout_ms,
            lease_seconds=settings.task_lease_seconds,
            poll_interval_ms=settings.task_poll_interval_ms,
            audit=audit,
            auto_start=False,
        )
    elif task_engine_mode == "queue":
        task_engine: TaskEngine = QueueTaskEngine(
            task_repository,
            workers=settings.queue_workers,
            max_retries=settings.task_retry_max,
            retry_backoff_ms=settings.task_retry_backoff_ms,
            task_timeout_ms=settings.task_timeout_ms,
            audit=audit,
        )
    else:
        task_engine = SynchronousTaskEngine()
    idempotency_service = IdempotencyService(
        db=db, settings=settings, audit=audit, metrics=metrics
    )
    task_lifecycle_service = TaskLifecycleService(
        task_repository=task_repository,
        task_engine=task_engine,
        audit=audit,
    )

    orchestrator = GenerationOrchestrator(
        db=db,
        settings=settings,
        ingress=ingress,
        audit=audit,
        memory_service=memory_service,
        harness_engine=harness_engine,
        provider_registry=provider_registry,
        quality_gate=quality_gate,
        postprocessor=postprocessor,
        task_repository=task_repository,
        metrics=metrics,
        model_registry=model_registry,
        model_router=model_router,
        circuit_breaker=circuit_breaker,
        quota_service=quota_service,
        failure_mode_library=failure_mode_library,
        shadow_eval_service=shadow_eval_service,
        input_guard=input_guard,
    )

    nodes: dict[str, Any] = build_media_nodes(object_store, vector_store, settings)
    video_pipeline = VideoPipeline(
        db=db,
        object_store=object_store,
        vector_store=vector_store,
        memory_service=memory_service,
        audit=audit,
        nodes=nodes,
        quality_gate=quality_gate,
        deduplicator=deduplicator,
        settings=settings,
        policy_engine=policy_engine,
    )
    video_version_service = VideoVersionService(db)
    video_service = VideoService(
        db=db,
        settings=settings,
        ingress=ingress,
        audit=audit,
        task_repository=task_repository,
        task_engine=task_engine,
        pipeline=video_pipeline,
        video_fingerprinter=video_fingerprinter,
        cache=cache if settings.redis_url else None,
        metrics=metrics,
        version_service=video_version_service,
        url_guard=url_guard,
        virus_scan_service=virus_scan_service,
    )
    generation_job_service = GenerationJobService(
        task_repository=task_repository,
        task_engine=task_engine,
        orchestrator=orchestrator,
        settings=settings,
        audit=audit,
        watermark_service=watermark_service,
        event_bus=event_bus,
        outbox_service=outbox_service,
    )
    def _dispatch_outbox_event(message: dict[str, Any]) -> Any:
        payload = dict(message.get("payload") or {})
        return event_bus.dispatch_event(
            str(payload.get("event_id") or ""),
            tenant_id=str(payload.get("tenant_id") or "") or None,
        )

    outbox_worker = OutboxWorker(
        outbox_service,
        {
            "event.publish": generation_job_service._publish_outbox_event,
            "event.dispatch": _dispatch_outbox_event,
        },
    )
    scheduler_service = SchedulerService(
        db, tick_seconds=settings.scheduler_tick_seconds
    )

    def _run_memory_reconcile_job(job: dict[str, Any]) -> dict[str, Any]:
        payload = dict(job.get("payload") or {})
        tenant = str(payload.get("tenant_id") or settings.default_tenant_id)
        return memory_reconciler.reconcile(tenant, limit=int(payload.get("limit") or 500))

    def _run_memory_decay_job(job: dict[str, Any]) -> dict[str, Any]:
        payload = dict(job.get("payload") or {})
        return memory_service.apply_decay(
            tenant_id=payload.get("tenant_id"),
            force=bool(payload.get("force", False)),
        )

    def _run_retention_job(job: dict[str, Any]) -> dict[str, Any]:
        payload = dict(job.get("payload") or {})
        return compliance_service.run_retention(
            tenant_id=str(payload.get("tenant_id") or settings.default_tenant_id),
            days=payload.get("days"),
            dry_run=bool(payload.get("dry_run", False)),
            requested_by="scheduler",
        )

    def _run_storage_tiering_job(job: dict[str, Any]) -> dict[str, Any]:
        payload = dict(job.get("payload") or {})
        return storage_tiering_service.run(
            tenant_id=str(payload.get("tenant_id") or settings.default_tenant_id),
            days=payload.get("days"),
            dry_run=bool(payload.get("dry_run", False)),
            requested_by="scheduler",
        )

    def _run_artifact_object_reconcile_job(job: dict[str, Any]) -> dict[str, Any]:
        payload = dict(job.get("payload") or {})
        return artifact_object_reconciler.reconcile(
            str(payload.get("tenant_id") or settings.default_tenant_id),
            limit=int(payload.get("limit") or 500),
            repair_metadata=bool(payload.get("repair_metadata", False)),
            requested_by="scheduler",
        )

    def _run_alert_notification_job(job: dict[str, Any]) -> dict[str, Any]:
        from app.core.observability.snapshot import build_metrics_payload

        return alert_notification_service.dispatch(build_metrics_payload(container))

    def _run_webhook_pending_job(job: dict[str, Any]) -> dict[str, Any]:
        return webhook_delivery_worker.run_once()

    def _run_outbox_dispatch_job(job: dict[str, Any]) -> dict[str, Any]:
        return outbox_worker.run_once()

    def _run_generation_polling_reconcile_job(job: dict[str, Any]) -> dict[str, Any]:
        payload = dict(job.get("payload") or {})
        return generation_job_service.reconcile_pending(limit=int(payload.get("limit") or 20))

    def _run_dlq_replay_job(job: dict[str, Any]) -> dict[str, Any]:
        payload = dict(job.get("payload") or {})
        tenant = str(payload.get("tenant_id") or settings.default_tenant_id)
        listed = event_bus.list_dlq(
            tenant, status="open", limit=int(payload.get("limit") or 20)
        )
        results = [
            event_bus.replay_dlq(str(item["dlq_id"]), tenant_id=tenant)
            for item in listed.get("items") or []
        ]
        return {
            "tenant_id": tenant,
            "attempted": len(results),
            "replayed": sum(1 for item in results if item.get("success")),
        }

    scheduler_handlers = {
        "memory.vector_reconcile": _run_memory_reconcile_job,
        "storage.object_reconcile": _run_artifact_object_reconcile_job,
        "memory.decay": _run_memory_decay_job,
        "compliance.retention": _run_retention_job,
        "storage.tiering": _run_storage_tiering_job,
        "events.webhooks.process_pending": _run_webhook_pending_job,
        "alerts.notify": _run_alert_notification_job,
        "events.outbox.dispatch": _run_outbox_dispatch_job,
        "events.dlq.replay": _run_dlq_replay_job,
        "generation.polling.reconcile": _run_generation_polling_reconcile_job,
    }
    scheduler_worker = SchedulerWorker(
        scheduler_service,
        scheduler_handlers,
        poll_interval_seconds=settings.scheduler_tick_seconds,
    )
    if settings.scheduler_enabled:
        for name, job_type, interval, payload in (
            ("memory-vector-reconcile", "memory.vector_reconcile", 3600, {"tenant_id": settings.default_tenant_id}),
            ("artifact-object-reconcile", "storage.object_reconcile", 3600, {"tenant_id": settings.default_tenant_id, "limit": 500, "repair_metadata": False}),
            ("memory-decay", "memory.decay", 86400, {"tenant_id": settings.default_tenant_id}),
            ("data-retention", "compliance.retention", 86400, {"tenant_id": settings.default_tenant_id, "dry_run": False}),
            ("storage-tiering", "storage.tiering", 86400, {"tenant_id": settings.default_tenant_id, "dry_run": False}),
            ("webhook-pending-delivery", "events.webhooks.process_pending", 30, {}),
            ("alert-notifications", "alerts.notify", 30, {}),
            ("outbox-dispatch", "events.outbox.dispatch", 10, {}),
            ("dlq-replay", "events.dlq.replay", 300, {"tenant_id": settings.default_tenant_id, "limit": 20}),
            ("generation-polling-reconcile", "generation.polling.reconcile", settings.generation_polling_reconcile_interval_seconds, {"limit": 20}),
        ):
            scheduler_service.register_job(
                name=name,
                job_type=job_type,
                interval_seconds=interval,
                payload=payload,
            )
    if isinstance(task_engine, DurableQueueTaskEngine):
        task_engine.register_handler("video_decompose", video_service.run_durable_job)
        task_engine.register_handler("generation", generation_job_service.run_durable_job)
        task_engine.start()
    callback_service = ProviderCallbackService(
        db=db,
        settings=settings,
        audit=audit,
        wake=task_engine.wake if isinstance(task_engine, DurableQueueTaskEngine) else None,
    )
    _log_degradations(
        audit,
        backend_status,
        tenant_id=settings.default_tenant_id,
        user_id=settings.default_user_id,
    )

    return Container(
        settings=settings,
        db=db,
        audit=audit,
        ingress=ingress,
        object_store=object_store,
        vector_store=vector_store,
        memory_backend=memory_backend,
        cache=cache,
        backend_status=backend_status,
        memory_store=memory_store,
        deduplicator=deduplicator,
        memory_service=memory_service,
        memory_reconciler=memory_reconciler,
        timeline_adapter=timeline_adapter,
        reranker=reranker,
        model_registry=model_registry,
        model_registry_admin=model_registry_admin,
        model_router=model_router,
        circuit_breaker=circuit_breaker,
        quota_service=quota_service,
        harness_engine=harness_engine,
        harness_admin=harness_admin,
        provider_registry=provider_registry,
        quality_gate=quality_gate,
        postprocessor=postprocessor,
        task_repository=task_repository,
        task_engine=task_engine,
        media_backends=media_backends,
        task_query_service=task_query_service,
        callback_service=callback_service,
        orchestrator=orchestrator,
        generation_job_service=generation_job_service,
        video_pipeline=video_pipeline,
        video_service=video_service,
        metrics=metrics,
        quality_runtime=quality_runtime,
        review_queue=ReviewQueueService(db),
        failure_mode_library=failure_mode_library,
        video_version_service=video_version_service,
        offline_eval_service=offline_eval_service,
        calibration_service=calibration_service,
        review_decision_service=review_decision_service,
        shadow_eval_service=shadow_eval_service,
        rate_limiter=rate_limiter,
        brainid_oidc=brainid_oidc,
        event_bus=event_bus,
        outbox_service=outbox_service,
        outbox_worker=outbox_worker,
        webhook_delivery_worker=webhook_delivery_worker,
        scheduler_service=scheduler_service,
        scheduler_worker=scheduler_worker,
        webhook_service=webhook_service,
        canvas_sync_service=canvas_sync_service,
        input_guard=input_guard,
        poison_guard=poison_guard,
        watermark_service=watermark_service,
        url_guard=url_guard,
        virus_scan_service=virus_scan_service,
        stream_moderation_service=stream_moderation_service,
        compliance_service=compliance_service,
        kms_service=kms_service,
        policy_engine=policy_engine,
        storage_tiering_service=storage_tiering_service,
        knowledge_graph_service=knowledge_graph_service,
        idempotency_service=idempotency_service,
        task_lifecycle_service=task_lifecycle_service,
        upstream_relay=UpstreamRelay(
            model_registry,
            credential_resolver=provider_credential_resolver.resolve,
        ),
        artifact_object_reconciler=artifact_object_reconciler,
        provider_credential_service=provider_credential_service,
        provider_credential_resolver=provider_credential_resolver,
        alert_notification_service=alert_notification_service,
    )


def _log_degradations(
    audit: AuditService,
    statuses: DegradationTracker,
    *,
    tenant_id: str,
    user_id: str,
) -> None:
    for status in statuses.degraded():
        try:
            audit.log(
                "backend.degraded",
                tenant_id=tenant_id,
                user_id=user_id,
                trace_id="startup",
                resource_type="backend",
                resource_id=status.component,
                status="warning",
                detail={
                    "requested": status.requested,
                    "effective": status.effective,
                    "reason": status.reason,
                },
            )
        except Exception:
            continue
