from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


def _env_path(name: str, default: Path) -> Path:
    value = os.getenv(name)
    return Path(value).expanduser().resolve() if value else default


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().casefold() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    base_dir: Path
    data_dir: Path
    db_path: Path
    object_dir: Path
    vector_path: Path
    harness_dir: Path
    default_tenant_id: str = "tenant_demo"
    default_user_id: str = "user_demo"
    max_prompt_chars: int = 20_000
    # Prompt fidelity is the product default: the vendor receives the user's
    # raw prompt. Harness templates and memory summaries stay internal unless
    # an operator explicitly opts in below.
    prompt_enhancement_enabled: bool = False
    prompt_enhancement_include_memory: bool = False
    max_recall_items: int = 8
    db_url: str | None = None
    memory_backend: str = "local"
    vector_backend: str = "sqlite"
    vector_dimensions: int = 96
    mem0_base_url: str | None = None
    mem0_api_key: str | None = None
    object_store: str = "local"
    redis_url: str | None = None
    minio_endpoint: str | None = None
    minio_access_key: str | None = None
    minio_secret_key: str | None = None
    minio_bucket: str | None = None
    s3_endpoint: str | None = None
    s3_access_key: str | None = None
    s3_secret_key: str | None = None
    s3_bucket: str | None = None
    s3_region: str = "us-east-1"
    db_connect_timeout_seconds: int = 3
    redis_connect_timeout_ms: int = 1_000
    profile: str = "local"
    production_readiness_strict: bool = True
    provider: str = "mock"
    task_engine: str = "synchronous"
    provider_fallback_to_mock: bool = False
    provider_timeout_ms: int = 30_000
    tokenhub_poll_interval_ms: int = 2_000
    tokenhub_poll_timeout_ms: int = 1_800_000
    queue_workers: int = 1
    task_timeout_ms: int = 60_000
    task_retry_max: int = 1
    task_retry_backoff_ms: int = 500
    task_lease_seconds: int = 120
    task_poll_interval_ms: int = 200
    scheduler_enabled: bool = False
    scheduler_tick_seconds: float = 1.0
    generation_polling_reconcile_interval_seconds: int = 30
    media_backend: str = "mock"
    preprocess_backend: str = "mock"
    scene_backend: str = "mock"
    scene_cut_threshold: float = 0.25
    keyframe_backend: str = "mock"
    ocr_backend: str = "mock"
    ocr_base_url: str | None = None
    ocr_api_key: str | None = None
    ocr_model: str | None = None
    ocr_timeout_ms: int = 30_000
    asr_backend: str = "mock"
    asr_base_url: str | None = None
    asr_api_key: str | None = None
    asr_model: str | None = None
    asr_timeout_ms: int = 60_000
    caption_backend: str = "mock"
    summary_backend: str = "mock"
    embedding_backend: str = "mock"
    media_ai_base_url: str | None = None
    media_ai_api_key: str | None = None
    media_caption_model: str | None = None
    media_summary_model: str | None = None
    media_embedding_model: str | None = None
    media_ai_timeout_ms: int = 30_000
    video_fingerprinter: str = "mock"
    callback_signing_secret: str | None = None
    doubao_api_key: str | None = None
    doubao_base_url: str = "https://ark.cn-beijing.volces.com/api/v3"
    doubao_vision_model: str | None = None
    doubao_summary_model: str | None = None
    doubao_embedding_model: str | None = None
    seedance_api_key: str | None = None
    seedance_base_url: str | None = None
    # V2-4 quality layer: defaults stay on deterministic rule/mock paths.
    quality_backend: str = "rule"
    quality_judge: str = "mock"
    vlm_judge: str = "mock"
    fast_gate_enabled: bool = True
    deep_judge_mode: str = "off"
    deep_judge_sample_rate: float = 0.1
    llm_judge_api_key: str | None = None
    llm_judge_base_url: str | None = None
    vlm_judge_api_key: str | None = None
    vlm_judge_base_url: str | None = None
    # V3-1 memory intelligence switches (defaults stay local/mock).
    memory_timeline_backend: str = "mock"
    hybrid_recall_enabled: bool = True
    reranker_backend: str = "mock"
    memory_decay_enabled: bool = False
    memory_decay_ttl_days: int = 90
    graphiti_endpoint: str | None = None
    graphiti_api_key: str | None = None
    qdrant_url: str | None = None
    qdrant_api_key: str | None = None
    qdrant_collection: str = "memory_gateway"
    qdrant_timeout_seconds: float = 2.0
    reranker_api_key: str | None = None
    reranker_base_url: str | None = None
    # V3-2 model routing / circuit breaker / quota / harness grayscale.
    model_routing_enabled: bool = False
    model_routing_strategy: str = "quality"
    model_registry_path: str | None = None
    model_registry_refresh_seconds: float = 2.0
    model_fallback_chain: str = ""
    circuit_breaker_enabled: bool = False
    circuit_breaker_failure_threshold: int = 3
    circuit_breaker_cooldown_seconds: int = 60
    circuit_breaker_shared_state: bool = False
    quota_enforcement_enabled: bool = False
    quota_window_seconds: int = 86400
    quota_max_tokens: int = 1_000_000
    quota_max_duration_ms: int = 3_600_000
    quota_max_calls: int = 10_000
    quota_max_cost_amount: float = -1.0
    quota_fallback_to_mock: bool = False
    harness_grayscale_enabled: bool = False
    # V3-3 recursive decomposition / semantic dedup / semantic judge / auto retry.
    recursive_decompose_enabled: bool = True
    incremental_decompose_enabled: bool = True
    semantic_dedup_enabled: bool = True
    semantic_dedup_duplicate_threshold: float = 0.92
    semantic_dedup_suspect_threshold: float = 0.78
    semantic_judge_backend: str = "mock"
    semantic_judge_api_key: str | None = None
    semantic_judge_base_url: str | None = None
    semantic_judge_model: str | None = None
    auto_retry_enabled: bool = False
    auto_retry_max_attempts: int = 2
    failure_mode_library_path: str | None = None
    # V3-4 offline regression eval / calibration / shadow evaluation.
    offline_eval_backend: str = "mock"
    offline_eval_dataset_path: str | None = None
    threshold_calibration_enabled: bool = False
    shadow_eval_enabled: bool = False
    shadow_eval_sample_rate: float = 0.0
    offline_eval_api_key: str | None = None
    offline_eval_base_url: str | None = None
    offline_eval_model: str | None = None
    # BrainID OIDC user session / service token auth; admin is needed only for config.
    auth_enabled: bool = False
    service_token: str | None = None
    service_token_allowed_tenants: str = ""
    brainid_oidc_issuer: str | None = None
    brainid_oidc_client_id: str | None = None
    brainid_oidc_client_secret: str | None = None
    brainid_oidc_redirect_uri: str | None = None
    brainid_oidc_post_logout_redirect_uri: str | None = None
    brainid_oidc_logout_jwks_uri: str | None = None
    brainid_oidc_success_redirect_uri: str = "/"
    brainid_oidc_scopes: str = "openid profile email"
    brainid_oidc_state_ttl_seconds: int = 300
    brainid_oidc_allow_non_admin_sessions: bool = False
    admin_session_secret: str | None = None
    admin_session_ttl_seconds: int = 28800
    rate_limit_enabled: bool = False
    rate_limit_rpm: int = 600
    kms_backend: str = "local"
    kms_vault_url: str | None = None
    kms_vault_token: str | None = None
    # V4-2 event bus / webhook / canvas sync.
    event_bus_backend: str = "local"
    event_bus_enabled: bool = True
    event_bus_async_dispatch_enabled: bool = False
    webhook_enabled: bool = False
    webhook_signing_secret: str | None = None
    webhook_timeout_ms: int = 5000
    webhook_max_retries: int = 3
    webhook_retry_backoff_ms: int = 500
    webhook_async_delivery_enabled: bool = False
    webhook_async_poll_interval_seconds: float = 1.0
    dlq_enabled: bool = True
    canvas_sync_enabled: bool = False
    kafka_bootstrap_servers: str | None = None
    rabbitmq_url: str | None = None
    nats_url: str | None = None
    # V4-3 security / compliance.
    compliance_enabled: bool = True
    prompt_injection_guard_enabled: bool = True
    memory_poisoning_guard_enabled: bool = True
    aigc_watermark_enabled: bool = False
    aigc_watermark_mode: str = "metadata"
    data_retention_enabled: bool = False
    data_retention_days: int = 90
    deletion_request_enabled: bool = True
    stream_moderation_enabled: bool = False
    stream_chunk_size: int = 512
    url_fetch_guard_enabled: bool = True
    url_fetch_allow_localhost: bool = True
    url_fetch_allowed_hosts: str | None = None
    virus_scan_enabled: bool = False
    virus_scan_backend: str = "mock"
    clamav_host: str | None = None
    clamav_port: int | None = None
    kms_strict_mode: bool = False
    # V4-4 policy engine / storage tiering / multimodal / knowledge graph.
    policy_engine_enabled: bool = True
    policy_dir: str = "configs/policies"
    policy_dry_run: bool = False
    storage_tiering_enabled: bool = False
    storage_cold_after_days: int = 30
    storage_archive_prefix: str | None = None
    multimodal_enabled: bool = False
    knowledge_graph_enabled: bool = False
    # V5-1 idempotent generation submission (active only when Idempotency-Key is sent).
    idempotency_enabled: bool = True
    idempotency_ttl_hours: int = 24
    idempotency_in_progress_timeout_seconds: int = 300
    # V5-4 observability/alerting thresholds (stateless evaluation on /metrics).
    alerting_enabled: bool = True
    alert_min_samples: int = 5
    alert_task_failure_rate_threshold: float = 0.20
    alert_quality_fail_rate_threshold: float = 0.20
    alert_provider_failure_rate_threshold: float = 0.20
    alert_task_latency_ms: int = 60_000
    alert_queue_backlog_threshold: int = 20
    alert_queue_age_seconds: int = 300
    alert_dlq_open_threshold: int = 1
    alert_quota_usage_ratio_threshold: float = 0.90
    alert_cost_placeholder_threshold: float = 0.0
    alert_notifications_enabled: bool = False
    alert_webhook_url: str | None = None
    alert_notification_cooldown_seconds: int = 300
    alert_notification_timeout_ms: int = 5000
    alert_notification_retry_backoff_ms: int = 1000
    alert_webhook_secret: str | None = None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    base_dir = _env_path(
        "MEMORY_GATEWAY_BASE_DIR",
        Path(__file__).resolve().parents[3],
    )
    data_dir = _env_path("MEMORY_GATEWAY_DATA_DIR", base_dir / "data")
    return Settings(
        base_dir=base_dir,
        data_dir=data_dir,
        db_path=_env_path("MEMORY_GATEWAY_DB_PATH", data_dir / "memory_gateway.db"),
        object_dir=_env_path("MEMORY_GATEWAY_OBJECT_DIR", data_dir / "objects"),
        vector_path=_env_path("MEMORY_GATEWAY_VECTOR_PATH", data_dir / "vectors.json"),
        harness_dir=_env_path(
            "MEMORY_GATEWAY_HARNESS_DIR", base_dir / "configs" / "harness"
        ),
        default_tenant_id=os.getenv("MEMORY_GATEWAY_DEFAULT_TENANT", "tenant_demo"),
        default_user_id=os.getenv("MEMORY_GATEWAY_DEFAULT_USER", "user_demo"),
        max_prompt_chars=max(
            1, _env_int("MEMORY_GATEWAY_MAX_PROMPT_CHARS", 20_000)
        ),
        prompt_enhancement_enabled=_env_bool(
            "MEMORY_GATEWAY_PROMPT_ENHANCEMENT_ENABLED", False
        ),
        prompt_enhancement_include_memory=_env_bool(
            "MEMORY_GATEWAY_PROMPT_ENHANCEMENT_INCLUDE_MEMORY", False
        ),
        db_url=os.getenv("MEMORY_GATEWAY_DB_URL"),
        memory_backend=os.getenv("MEMORY_GATEWAY_MEMORY_BACKEND", "local"),
        vector_backend=os.getenv("MEMORY_GATEWAY_VECTOR_BACKEND", "sqlite"),
        vector_dimensions=_env_int("MEMORY_GATEWAY_VECTOR_DIMENSIONS", 96),
        mem0_base_url=os.getenv("MEM0_BASE_URL")
        or os.getenv("MEMORY_GATEWAY_MEM0_BASE_URL"),
        mem0_api_key=os.getenv("MEM0_API_KEY")
        or os.getenv("MEMORY_GATEWAY_MEM0_API_KEY"),
        object_store=os.getenv("MEMORY_GATEWAY_OBJECT_STORE", "local"),
        redis_url=os.getenv("REDIS_URL"),
        minio_endpoint=os.getenv("MINIO_ENDPOINT"),
        minio_access_key=os.getenv("MINIO_ACCESS_KEY"),
        minio_secret_key=os.getenv("MINIO_SECRET_KEY"),
        minio_bucket=os.getenv("MINIO_BUCKET"),
        s3_endpoint=os.getenv("S3_ENDPOINT"),
        s3_access_key=os.getenv("S3_ACCESS_KEY"),
        s3_secret_key=os.getenv("S3_SECRET_KEY"),
        s3_bucket=os.getenv("S3_BUCKET"),
        s3_region=os.getenv("S3_REGION", "us-east-1"),
        db_connect_timeout_seconds=_env_int(
            "MEMORY_GATEWAY_DB_CONNECT_TIMEOUT_SECONDS", 3
        ),
        redis_connect_timeout_ms=_env_int(
            "MEMORY_GATEWAY_REDIS_CONNECT_TIMEOUT_MS", 1_000
        ),
        profile=os.getenv("MEMORY_GATEWAY_PROFILE", "local"),
        production_readiness_strict=_env_bool(
            "MEMORY_GATEWAY_PRODUCTION_READINESS_STRICT", True
        ),
        provider=os.getenv("MEMORY_GATEWAY_PROVIDER", "mock"),
        task_engine=os.getenv("MEMORY_GATEWAY_TASK_ENGINE", "synchronous"),
        provider_fallback_to_mock=_env_bool(
            "MEMORY_GATEWAY_PROVIDER_FALLBACK_TO_MOCK", False
        ),
        provider_timeout_ms=_env_int(
            "MEMORY_GATEWAY_PROVIDER_TIMEOUT_MS", 30_000
        ),
        tokenhub_poll_interval_ms=max(
            0, _env_int("MEMORY_GATEWAY_TOKENHUB_POLL_INTERVAL_MS", 2_000)
        ),
        tokenhub_poll_timeout_ms=max(
            1, _env_int("MEMORY_GATEWAY_TOKENHUB_POLL_TIMEOUT_MS", 1_800_000)
        ),
        queue_workers=_env_int("MEMORY_GATEWAY_QUEUE_WORKERS", 1),
        task_timeout_ms=_env_int("MEMORY_GATEWAY_TASK_TIMEOUT_MS", 60_000),
        task_retry_max=_env_int("MEMORY_GATEWAY_TASK_RETRY_MAX", 1),
        task_retry_backoff_ms=_env_int(
            "MEMORY_GATEWAY_TASK_RETRY_BACKOFF_MS", 500
        ),
        task_lease_seconds=max(
            1, _env_int("MEMORY_GATEWAY_TASK_LEASE_SECONDS", 120)
        ),
        task_poll_interval_ms=max(
            10, _env_int("MEMORY_GATEWAY_TASK_POLL_INTERVAL_MS", 200)
        ),
        scheduler_enabled=_env_bool("MEMORY_GATEWAY_SCHEDULER_ENABLED", False),
        scheduler_tick_seconds=max(
            0.05, _env_float("MEMORY_GATEWAY_SCHEDULER_TICK_SECONDS", 1.0)
        ),
        generation_polling_reconcile_interval_seconds=max(
            1,
            _env_int(
                "MEMORY_GATEWAY_GENERATION_POLLING_RECONCILE_INTERVAL_SECONDS", 30
            ),
        ),
        media_backend=os.getenv("MEMORY_GATEWAY_MEDIA_BACKEND", "mock"),
        preprocess_backend=os.getenv("MEMORY_GATEWAY_PREPROCESS_BACKEND", "mock"),
        scene_backend=os.getenv("MEMORY_GATEWAY_SCENE_BACKEND", "mock"),
        scene_cut_threshold=max(0.01, min(1.0, _env_float("MEMORY_GATEWAY_SCENE_CUT_THRESHOLD", 0.25))),
        keyframe_backend=os.getenv("MEMORY_GATEWAY_KEYFRAME_BACKEND", "mock"),
        ocr_backend=os.getenv("MEMORY_GATEWAY_OCR_BACKEND", "mock"),
        ocr_base_url=os.getenv("MEMORY_GATEWAY_OCR_BASE_URL") or None,
        ocr_api_key=os.getenv("OCR_API_KEY") or None,
        ocr_model=os.getenv("MEMORY_GATEWAY_OCR_MODEL") or None,
        ocr_timeout_ms=max(100, _env_int("MEMORY_GATEWAY_OCR_TIMEOUT_MS", 30_000)),
        asr_backend=os.getenv("MEMORY_GATEWAY_ASR_BACKEND", "mock"),
        asr_base_url=os.getenv("MEMORY_GATEWAY_ASR_BASE_URL") or None,
        asr_api_key=os.getenv("ASR_API_KEY") or None,
        asr_model=os.getenv("MEMORY_GATEWAY_ASR_MODEL") or None,
        asr_timeout_ms=max(100, _env_int("MEMORY_GATEWAY_ASR_TIMEOUT_MS", 60_000)),
        caption_backend=os.getenv("MEMORY_GATEWAY_CAPTION_BACKEND", "mock"),
        summary_backend=os.getenv("MEMORY_GATEWAY_SUMMARY_BACKEND", "mock"),
        embedding_backend=os.getenv("MEMORY_GATEWAY_EMBEDDING_BACKEND", "mock"),
        media_ai_base_url=os.getenv("MEMORY_GATEWAY_MEDIA_AI_BASE_URL") or None,
        media_ai_api_key=os.getenv("MEDIA_AI_API_KEY") or None,
        media_caption_model=os.getenv("MEMORY_GATEWAY_MEDIA_CAPTION_MODEL") or None,
        media_summary_model=os.getenv("MEMORY_GATEWAY_MEDIA_SUMMARY_MODEL") or None,
        media_embedding_model=os.getenv("MEMORY_GATEWAY_MEDIA_EMBEDDING_MODEL") or None,
        media_ai_timeout_ms=max(100, _env_int("MEMORY_GATEWAY_MEDIA_AI_TIMEOUT_MS", 30_000)),
        video_fingerprinter=os.getenv("MEMORY_GATEWAY_VIDEO_FINGERPRINTER", "mock"),
        callback_signing_secret=os.getenv(
            "MEMORY_GATEWAY_CALLBACK_SIGNING_SECRET"
        ),
        doubao_api_key=os.getenv("DOUBAO_API_KEY"),
        doubao_base_url=os.getenv(
            "DOUBAO_BASE_URL",
            "https://ark.cn-beijing.volces.com/api/v3",
        ),
        doubao_vision_model=os.getenv("DOUBAO_VISION_MODEL") or None,
        doubao_summary_model=os.getenv("DOUBAO_SUMMARY_MODEL") or None,
        doubao_embedding_model=os.getenv("DOUBAO_EMBEDDING_MODEL") or None,
        seedance_api_key=os.getenv("SEEDANCE_API_KEY"),
        seedance_base_url=os.getenv("SEEDANCE_BASE_URL"),
        quality_backend=os.getenv("MEMORY_GATEWAY_QUALITY_BACKEND", "rule"),
        quality_judge=os.getenv("MEMORY_GATEWAY_QUALITY_JUDGE", "mock"),
        vlm_judge=os.getenv("MEMORY_GATEWAY_VLM_JUDGE", "mock"),
        fast_gate_enabled=_env_bool("MEMORY_GATEWAY_FAST_GATE_ENABLED", True),
        deep_judge_mode=os.getenv("MEMORY_GATEWAY_DEEP_JUDGE_MODE", "off"),
        deep_judge_sample_rate=max(
            0.0,
            min(
                1.0,
                _env_float("MEMORY_GATEWAY_DEEP_JUDGE_SAMPLE_RATE", 0.1),
            ),
        ),
        llm_judge_api_key=os.getenv("LLM_JUDGE_API_KEY"),
        llm_judge_base_url=os.getenv("LLM_JUDGE_BASE_URL"),
        vlm_judge_api_key=os.getenv("VLM_JUDGE_API_KEY"),
        vlm_judge_base_url=os.getenv("VLM_JUDGE_BASE_URL"),
        memory_timeline_backend=os.getenv(
            "MEMORY_GATEWAY_MEMORY_TIMELINE_BACKEND", "mock"
        ),
        hybrid_recall_enabled=_env_bool(
            "MEMORY_GATEWAY_HYBRID_RECALL_ENABLED", True
        ),
        reranker_backend=os.getenv("MEMORY_GATEWAY_RERANKER_BACKEND", "mock"),
        memory_decay_enabled=_env_bool(
            "MEMORY_GATEWAY_MEMORY_DECAY_ENABLED", False
        ),
        memory_decay_ttl_days=max(
            1, _env_int("MEMORY_GATEWAY_MEMORY_DECAY_TTL_DAYS", 90)
        ),
        graphiti_endpoint=os.getenv("GRAPHITI_ENDPOINT"),
        graphiti_api_key=os.getenv("GRAPHITI_API_KEY"),
        qdrant_url=os.getenv("QDRANT_URL"),
        qdrant_api_key=os.getenv("QDRANT_API_KEY"),
        qdrant_collection=os.getenv("QDRANT_COLLECTION", "memory_gateway"),
        qdrant_timeout_seconds=max(
            0.1, _env_float("QDRANT_TIMEOUT_SECONDS", 2.0)
        ),
        reranker_api_key=os.getenv("RERANKER_API_KEY"),
        reranker_base_url=os.getenv("RERANKER_BASE_URL"),
        model_routing_enabled=_env_bool(
            "MEMORY_GATEWAY_MODEL_ROUTING_ENABLED", False
        ),
        model_routing_strategy=os.getenv(
            "MEMORY_GATEWAY_MODEL_ROUTING_STRATEGY", "quality"
        ),
        model_registry_path=os.getenv("MEMORY_GATEWAY_MODEL_REGISTRY_PATH"),
        model_registry_refresh_seconds=max(
            0.0, _env_float("MEMORY_GATEWAY_MODEL_REGISTRY_REFRESH_SECONDS", 2.0)
        ),
        model_fallback_chain=os.getenv("MEMORY_GATEWAY_MODEL_FALLBACK_CHAIN", ""),
        circuit_breaker_enabled=_env_bool(
            "MEMORY_GATEWAY_CIRCUIT_BREAKER_ENABLED", False
        ),
        circuit_breaker_shared_state=_env_bool(
            "MEMORY_GATEWAY_CIRCUIT_BREAKER_SHARED_STATE", False
        ),
        circuit_breaker_failure_threshold=max(
            1, _env_int("MEMORY_GATEWAY_CIRCUIT_BREAKER_FAILURE_THRESHOLD", 3)
        ),
        circuit_breaker_cooldown_seconds=max(
            0,
            _env_int("MEMORY_GATEWAY_CIRCUIT_BREAKER_COOLDOWN_SECONDS", 60),
        ),
        quota_enforcement_enabled=_env_bool(
            "MEMORY_GATEWAY_QUOTA_ENFORCEMENT_ENABLED", False
        ),
        quota_window_seconds=max(
            1, _env_int("MEMORY_GATEWAY_QUOTA_WINDOW_SECONDS", 86400)
        ),
        quota_max_tokens=_env_int("MEMORY_GATEWAY_QUOTA_MAX_TOKENS", 1_000_000),
        quota_max_duration_ms=_env_int(
            "MEMORY_GATEWAY_QUOTA_MAX_DURATION_MS", 3_600_000
        ),
        quota_max_calls=_env_int("MEMORY_GATEWAY_QUOTA_MAX_CALLS", 10_000),
        quota_max_cost_amount=_env_float("MEMORY_GATEWAY_QUOTA_MAX_COST_AMOUNT", -1.0),
        quota_fallback_to_mock=_env_bool(
            "MEMORY_GATEWAY_QUOTA_FALLBACK_TO_MOCK", False
        ),
        harness_grayscale_enabled=_env_bool(
            "MEMORY_GATEWAY_HARNESS_GRAYSCALE_ENABLED", False
        ),
        recursive_decompose_enabled=_env_bool(
            "MEMORY_GATEWAY_RECURSIVE_DECOMPOSE_ENABLED", True
        ),
        incremental_decompose_enabled=_env_bool(
            "MEMORY_GATEWAY_INCREMENTAL_DECOMPOSE_ENABLED", True
        ),
        semantic_dedup_enabled=_env_bool(
            "MEMORY_GATEWAY_SEMANTIC_DEDUP_ENABLED", True
        ),
        semantic_dedup_duplicate_threshold=max(
            0.0,
            min(
                1.0,
                _env_float("MEMORY_GATEWAY_SEMANTIC_DEDUP_DUPLICATE_THRESHOLD", 0.92),
            ),
        ),
        semantic_dedup_suspect_threshold=max(
            0.0,
            min(
                1.0,
                _env_float("MEMORY_GATEWAY_SEMANTIC_DEDUP_SUSPECT_THRESHOLD", 0.78),
            ),
        ),
        semantic_judge_backend=os.getenv("MEMORY_GATEWAY_SEMANTIC_JUDGE_BACKEND", "mock"),
        semantic_judge_api_key=os.getenv("SEMANTIC_JUDGE_API_KEY"),
        semantic_judge_base_url=os.getenv("SEMANTIC_JUDGE_BASE_URL"),
        semantic_judge_model=os.getenv("SEMANTIC_JUDGE_MODEL"),
        auto_retry_enabled=_env_bool("MEMORY_GATEWAY_AUTO_RETRY_ENABLED", False),
        auto_retry_max_attempts=max(
            0, _env_int("MEMORY_GATEWAY_AUTO_RETRY_MAX_ATTEMPTS", 2)
        ),
        failure_mode_library_path=os.getenv("MEMORY_GATEWAY_FAILURE_MODE_LIBRARY_PATH"),
        offline_eval_backend=os.getenv("MEMORY_GATEWAY_OFFLINE_EVAL_BACKEND", "mock"),
        offline_eval_dataset_path=os.getenv("MEMORY_GATEWAY_OFFLINE_EVAL_DATASET_PATH"),
        threshold_calibration_enabled=_env_bool(
            "MEMORY_GATEWAY_THRESHOLD_CALIBRATION_ENABLED", False
        ),
        shadow_eval_enabled=_env_bool(
            "MEMORY_GATEWAY_SHADOW_EVAL_ENABLED", False
        ),
        shadow_eval_sample_rate=max(
            0.0,
            min(
                1.0, _env_float("MEMORY_GATEWAY_SHADOW_EVAL_SAMPLE_RATE", 0.0)
            ),
        ),
        offline_eval_api_key=os.getenv("OFFLINE_EVAL_API_KEY"),
        offline_eval_base_url=os.getenv("OFFLINE_EVAL_BASE_URL"),
        offline_eval_model=os.getenv("OFFLINE_EVAL_MODEL"),
        auth_enabled=_env_bool("MEMORY_GATEWAY_AUTH_ENABLED", False),
        service_token=(os.getenv("MEMORY_GATEWAY_SERVICE_TOKEN") or "").strip()
        or None,
        service_token_allowed_tenants=os.getenv(
            "MEMORY_GATEWAY_SERVICE_TOKEN_ALLOWED_TENANTS", ""
        ).strip(),
        brainid_oidc_issuer=(os.getenv("BRAINID_OIDC_ISSUER") or "").strip() or None,
        brainid_oidc_client_id=(os.getenv("BRAINID_OIDC_CLIENT_ID") or "").strip() or None,
        brainid_oidc_client_secret=(os.getenv("BRAINID_OIDC_CLIENT_SECRET") or "").strip() or None,
        brainid_oidc_redirect_uri=(os.getenv("BRAINID_OIDC_REDIRECT_URI") or "").strip() or None,
        brainid_oidc_post_logout_redirect_uri=(
            os.getenv("BRAINID_OIDC_POST_LOGOUT_REDIRECT_URI") or ""
        ).strip()
        or None,
        brainid_oidc_logout_jwks_uri=(
            os.getenv("BRAINID_OIDC_LOGOUT_JWKS_URI") or ""
        ).strip()
        or None,
        brainid_oidc_success_redirect_uri=os.getenv("HEART_OIDC_SUCCESS_REDIRECT_URI", "/"),
        brainid_oidc_scopes=os.getenv("BRAINID_OIDC_SCOPES", "openid profile email"),
        brainid_oidc_state_ttl_seconds=max(30, _env_int("BRAINID_OIDC_STATE_TTL_SECONDS", 300)),
        brainid_oidc_allow_non_admin_sessions=_env_bool(
            "BRAINID_OIDC_ALLOW_NON_ADMIN_SESSIONS", False
        ),
        admin_session_secret=(os.getenv("HEART_ADMIN_SESSION_SECRET") or os.getenv("BRAINID_OIDC_CLIENT_SECRET") or "").strip() or None,
        admin_session_ttl_seconds=max(60, _env_int("HEART_ADMIN_SESSION_TTL_SECONDS", 28800)),
        rate_limit_enabled=_env_bool(
            "MEMORY_GATEWAY_RATE_LIMIT_ENABLED", False
        ),
        rate_limit_rpm=max(1, _env_int("MEMORY_GATEWAY_RATE_LIMIT_RPM", 600)),
        kms_backend=os.getenv("MEMORY_GATEWAY_KMS_BACKEND", "local"),
        kms_vault_url=os.getenv("KMS_VAULT_URL"),
        kms_vault_token=os.getenv("KMS_VAULT_TOKEN"),
        event_bus_backend=os.getenv("MEMORY_GATEWAY_EVENT_BUS_BACKEND", "local"),
        event_bus_enabled=_env_bool("MEMORY_GATEWAY_EVENT_BUS_ENABLED", True),
        event_bus_async_dispatch_enabled=_env_bool(
            "MEMORY_GATEWAY_EVENT_BUS_ASYNC_DISPATCH_ENABLED", False
        ),
        webhook_enabled=_env_bool("MEMORY_GATEWAY_WEBHOOK_ENABLED", False),
        webhook_signing_secret=os.getenv("MEMORY_GATEWAY_WEBHOOK_SIGNING_SECRET"),
        webhook_timeout_ms=max(1, _env_int("MEMORY_GATEWAY_WEBHOOK_TIMEOUT_MS", 5000)),
        webhook_max_retries=max(0, _env_int("MEMORY_GATEWAY_WEBHOOK_MAX_RETRIES", 3)),
        webhook_async_delivery_enabled=_env_bool(
            "MEMORY_GATEWAY_WEBHOOK_ASYNC_DELIVERY_ENABLED", False
        ),
        webhook_async_poll_interval_seconds=max(
            0.05, _env_float("MEMORY_GATEWAY_WEBHOOK_ASYNC_POLL_INTERVAL_SECONDS", 1.0)
        ),
        webhook_retry_backoff_ms=max(
            0, _env_int("MEMORY_GATEWAY_WEBHOOK_RETRY_BACKOFF_MS", 500)
        ),
        dlq_enabled=_env_bool("MEMORY_GATEWAY_DLQ_ENABLED", True),
        canvas_sync_enabled=_env_bool("MEMORY_GATEWAY_CANVAS_SYNC_ENABLED", False),
        kafka_bootstrap_servers=os.getenv("KAFKA_BOOTSTRAP_SERVERS"),
        rabbitmq_url=os.getenv("RABBITMQ_URL"),
        nats_url=os.getenv("NATS_URL"),
        compliance_enabled=_env_bool("MEMORY_GATEWAY_COMPLIANCE_ENABLED", True),
        prompt_injection_guard_enabled=_env_bool(
            "MEMORY_GATEWAY_PROMPT_INJECTION_GUARD_ENABLED", True
        ),
        memory_poisoning_guard_enabled=_env_bool(
            "MEMORY_GATEWAY_MEMORY_POISONING_GUARD_ENABLED", True
        ),
        aigc_watermark_enabled=_env_bool(
            "MEMORY_GATEWAY_AIGC_WATERMARK_ENABLED", False
        ),
        aigc_watermark_mode=os.getenv(
            "MEMORY_GATEWAY_AIGC_WATERMARK_MODE", "metadata"
        ),
        data_retention_enabled=_env_bool(
            "MEMORY_GATEWAY_DATA_RETENTION_ENABLED", False
        ),
        data_retention_days=max(
            1, _env_int("MEMORY_GATEWAY_DATA_RETENTION_DAYS", 90)
        ),
        deletion_request_enabled=_env_bool(
            "MEMORY_GATEWAY_DELETION_REQUEST_ENABLED", True
        ),
        stream_moderation_enabled=_env_bool(
            "MEMORY_GATEWAY_STREAM_MODERATION_ENABLED", False
        ),
        stream_chunk_size=max(
            1, _env_int("MEMORY_GATEWAY_STREAM_CHUNK_SIZE", 512)
        ),
        url_fetch_guard_enabled=_env_bool(
            "MEMORY_GATEWAY_URL_FETCH_GUARD_ENABLED", True
        ),
        url_fetch_allow_localhost=_env_bool(
            "MEMORY_GATEWAY_URL_FETCH_ALLOW_LOCALHOST", True
        ),
        url_fetch_allowed_hosts=os.getenv(
            "MEMORY_GATEWAY_URL_FETCH_ALLOWED_HOSTS"
        ),
        virus_scan_enabled=_env_bool("MEMORY_GATEWAY_VIRUS_SCAN_ENABLED", False),
        virus_scan_backend=os.getenv("MEMORY_GATEWAY_VIRUS_SCAN_BACKEND", "mock"),
        clamav_host=os.getenv("CLAMAV_HOST"),
        clamav_port=(
            _env_int("CLAMAV_PORT", 0) or None
            if os.getenv("CLAMAV_PORT")
            else None
        ),
        kms_strict_mode=_env_bool("MEMORY_GATEWAY_KMS_STRICT_MODE", False),
        policy_engine_enabled=_env_bool(
            "MEMORY_GATEWAY_POLICY_ENGINE_ENABLED", True
        ),
        policy_dir=os.getenv("MEMORY_GATEWAY_POLICY_DIR", "configs/policies"),
        policy_dry_run=_env_bool("MEMORY_GATEWAY_POLICY_DRY_RUN", False),
        storage_tiering_enabled=_env_bool(
            "MEMORY_GATEWAY_STORAGE_TIERING_ENABLED", False
        ),
        storage_cold_after_days=max(
            1, _env_int("MEMORY_GATEWAY_STORAGE_COLD_AFTER_DAYS", 30)
        ),
        storage_archive_prefix=os.getenv(
            "MEMORY_GATEWAY_STORAGE_ARCHIVE_PREFIX"
        ),
        multimodal_enabled=_env_bool("MEMORY_GATEWAY_MULTIMODAL_ENABLED", False),
        knowledge_graph_enabled=_env_bool(
            "MEMORY_GATEWAY_KNOWLEDGE_GRAPH_ENABLED", False
        ),
        idempotency_enabled=_env_bool("MEMORY_GATEWAY_IDEMPOTENCY_ENABLED", True),
        idempotency_ttl_hours=max(
            1, min(168, _env_int("MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS", 24))
        ),
        idempotency_in_progress_timeout_seconds=max(
            1,
            min(
                3600,
                _env_int(
                    "MEMORY_GATEWAY_IDEMPOTENCY_IN_PROGRESS_TIMEOUT_SECONDS", 300
                ),
            ),
        ),
        alerting_enabled=_env_bool("MEMORY_GATEWAY_ALERTING_ENABLED", True),
        alert_min_samples=max(
            1, _env_int("MEMORY_GATEWAY_ALERT_MIN_SAMPLES", 5)
        ),
        alert_task_failure_rate_threshold=max(
            0.0, min(1.0, _env_float("MEMORY_GATEWAY_ALERT_TASK_FAILURE_RATE_THRESHOLD", 0.20))
        ),
        alert_quality_fail_rate_threshold=max(
            0.0, min(1.0, _env_float("MEMORY_GATEWAY_ALERT_QUALITY_FAIL_RATE_THRESHOLD", 0.20))
        ),
        alert_provider_failure_rate_threshold=max(
            0.0, min(1.0, _env_float("MEMORY_GATEWAY_ALERT_PROVIDER_FAILURE_RATE_THRESHOLD", 0.20))
        ),
        alert_task_latency_ms=max(
            1, _env_int("MEMORY_GATEWAY_ALERT_TASK_LATENCY_MS", 60_000)
        ),
        alert_queue_backlog_threshold=max(
            1, _env_int("MEMORY_GATEWAY_ALERT_QUEUE_BACKLOG_THRESHOLD", 20)
        ),
        alert_queue_age_seconds=max(
            1, _env_int("MEMORY_GATEWAY_ALERT_QUEUE_AGE_SECONDS", 300)
        ),
        alert_dlq_open_threshold=max(
            1, _env_int("MEMORY_GATEWAY_ALERT_DLQ_OPEN_THRESHOLD", 1)
        ),
        alert_quota_usage_ratio_threshold=max(
            0.0, _env_float("MEMORY_GATEWAY_ALERT_QUOTA_USAGE_RATIO_THRESHOLD", 0.90)
        ),
        alert_cost_placeholder_threshold=max(
            0.0, _env_float("MEMORY_GATEWAY_ALERT_COST_PLACEHOLDER_THRESHOLD", 0.0)
        ),
        alert_notifications_enabled=_env_bool(
            "MEMORY_GATEWAY_ALERT_NOTIFICATIONS_ENABLED", False
        ),
        alert_webhook_url=os.getenv("MEMORY_GATEWAY_ALERT_WEBHOOK_URL") or None,
        alert_notification_cooldown_seconds=max(
            1, _env_int("MEMORY_GATEWAY_ALERT_NOTIFICATION_COOLDOWN_SECONDS", 300)
        ),
        alert_notification_timeout_ms=max(
            100, _env_int("MEMORY_GATEWAY_ALERT_NOTIFICATION_TIMEOUT_MS", 5000)
        ),
        alert_notification_retry_backoff_ms=max(
            0, _env_int("MEMORY_GATEWAY_ALERT_NOTIFICATION_RETRY_BACKOFF_MS", 1000)
        ),
        alert_webhook_secret=os.getenv("MEMORY_GATEWAY_ALERT_WEBHOOK_SECRET") or None,
    )
